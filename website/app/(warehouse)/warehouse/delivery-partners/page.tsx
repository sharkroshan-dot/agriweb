"use client";

import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSession } from "next-auth/react";
import { api } from "../../../lib/api/client";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../../components/ui/card";
import { Button } from "../../../components/ui/button";
import { Input } from "../../../components/ui/input";
import { Badge } from "../../../components/ui/badge";
import { Users, RefreshCw, Search, UserCheck, UserX, ArrowRightLeft, ShieldCheck, Truck } from "lucide-react";
import toast from "react-hot-toast";

const unwrap = (response: any) => response?.data?.data ?? response?.data ?? response ?? {};
const inrLabel = (value: any) => String(value ?? "").trim() || "Not provided";

export default function WarehouseDeliveryPartnersPage() {
  const { data: session } = useSession();
  const accessToken = (session as any)?.accessToken;
  const queryClient = useQueryClient();
  const [search, setSearch] = useState("");
  const [transferPartner, setTransferPartner] = useState<any>(null);
  const [targetFacility, setTargetFacility] = useState("");
  const [targetType, setTargetType] = useState("local_hub");

  const partnersQuery = useQuery({
    queryKey: ["warehouseDeliveryPartners"],
    queryFn: async () => unwrap(await api.get("/warehouse/me/delivery-partners")),
    enabled: Boolean(accessToken),
    refetchInterval: 20000,
    retry: 1,
  });
  const directoryQuery = useQuery({
    queryKey: ["facilityDeliveryPartnerDirectory"],
    queryFn: async () => unwrap(await api.get("/facility/me/delivery-partner-directory")),
    enabled: Boolean(accessToken && transferPartner),
    retry: 1,
  });

  const applications: any[] = partnersQuery.data?.applications || [];
  const directory: any[] = directoryQuery.data?.facilities || [];
  const visible = useMemo(() => applications.filter((partner: any) =>
    [partner.name, partner.phone, partner.email, partner.vehicleType, partner.vehicleNumber, partner.status]
      .join(" ").toLowerCase().includes(search.toLowerCase())
  ), [applications, search]);

  const refresh = () => queryClient.invalidateQueries({ queryKey: ["warehouseDeliveryPartners"] });
  const reviewMutation = useMutation({
    mutationFn: ({ applicationId, decision }: { applicationId: string; decision: "approve" | "reject" }) =>
      api.put("/warehouse/me/delivery-partners/applications/" + applicationId, undefined, { params: { decision } }),
    onSuccess: (response: any) => { toast.success(unwrap(response).message || "Application updated"); refresh(); },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not update application"),
  });
  const removeMutation = useMutation({
    mutationFn: (partnerId: string) => api.delete("/warehouse/me/delivery-partners/" + partnerId),
    onSuccess: (response: any) => { toast.success(unwrap(response).message || "Partner removed"); refresh(); },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not remove partner"),
  });
  const transferMutation = useMutation({
    mutationFn: () => api.post("/facility/me/delivery-partners/" + transferPartner.deliveryPartnerId + "/transfer-ownership", {
      targetFacilityId: targetFacility,
      targetFacilityType: targetType,
    }),
    onSuccess: (response: any) => {
      toast.success(unwrap(response).message || "Partner ownership transferred");
      setTransferPartner(null);
      setTargetFacility("");
      refresh();
    },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not transfer ownership"),
  });

  const counts = partnersQuery.data?.counts || {};
  const targetOptions = directory.filter((facility: any) => facility.facilityType === targetType);

  return (
    <div className="mx-auto max-w-7xl space-y-6">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-sm font-semibold text-emerald-700">Warehouse Delivery Network</p>
          <h1 className="mt-1 text-2xl font-bold tracking-tight">Delivery Partner Management</h1>
          <p className="mt-2 max-w-3xl text-sm text-muted-foreground">Approve and manage final-mile delivery partners owned by this warehouse. Farm pickup team membership is managed separately.</p>
        </div>
        <Button variant="outline" onClick={() => { partnersQuery.refetch(); directoryQuery.refetch(); }} disabled={partnersQuery.isFetching}>
          <RefreshCw className={"mr-2 h-4 w-4 " + (partnersQuery.isFetching ? "animate-spin" : "")}/>Refresh
        </Button>
      </header>

      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {[
          ["All applications", counts.all ?? applications.length],
          ["Pending approval", counts.pending ?? applications.filter((x: any) => x.status === "pending").length],
          ["Approved partners", counts.approved ?? applications.filter((x: any) => x.status === "approved").length],
          ["Rejected applications", counts.rejected ?? applications.filter((x: any) => x.status === "rejected").length],
        ].map(([label, value]: any) => <Card key={label}><CardContent className="p-4"><p className="text-xs text-muted-foreground">{label}</p><p className="mt-1 text-2xl font-bold tabular-nums">{partnersQuery.isError ? "—" : value}</p></CardContent></Card>)}
      </div>

      <Card>
        <CardHeader className="border-b">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div><CardTitle className="flex items-center gap-2"><Users className="h-5 w-5"/>Partner applications and members</CardTitle><CardDescription>Only verified delivery partners can be approved. One delivery partner can be owned by one facility at a time.</CardDescription></div>
            <div className="relative w-full sm:w-72"><Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground"/><Input className="pl-9" placeholder="Search name, phone or vehicle" value={search} onChange={(event) => setSearch(event.target.value)}/></div>
          </div>
        </CardHeader>
        <CardContent className="p-0">
          {partnersQuery.isLoading ? <p className="py-12 text-center text-sm text-muted-foreground">Loading delivery partners…</p>
            : partnersQuery.isError ? <p className="p-6 text-sm text-rose-700">Could not load warehouse delivery partners. Check the backend connection and refresh.</p>
            : visible.length === 0 ? <div className="space-y-5 p-6 sm:p-8">
              <div className="text-center"><Truck className="mx-auto mb-2 h-8 w-8 text-muted-foreground"/><p className="font-semibold">No delivery partner applications found</p><p className="mt-1 text-sm text-muted-foreground">This warehouse has no pending or approved partner applications yet.</p></div>
              <div className="grid gap-4 rounded-xl border bg-muted/20 p-4 md:grid-cols-2">
                <div className="space-y-2">
                  <p className="text-sm font-semibold">Partner onboarding</p>
                  <ol className="list-decimal space-y-1 pl-5 text-sm text-muted-foreground">
                    <li>The delivery partner signs in to their Delivery Partner account.</li>
                    <li>They complete verification and vehicle details in Profile.</li>
                    <li>They open Facility Membership, select this Main Warehouse and submit an application.</li>
                    <li>The application appears here for warehouse review.</li>
                  </ol>
                </div>
                <div className="space-y-2">
                  <p className="text-sm font-semibold">Warehouse operations</p>
                  <ul className="list-disc space-y-1 pl-5 text-sm text-muted-foreground">
                    <li>Approve only active, verified partners.</li>
                    <li>Approved partners can be selected for this warehouse’s nearby final-mile deliveries.</li>
                    <li>Transfer ownership or remove a partner after active assignments are completed or reassigned.</li>
                  </ul>
                  <div className="flex flex-wrap gap-2 pt-2">
                    <Button size="sm" variant="outline" onClick={() => partnersQuery.refetch()} disabled={partnersQuery.isFetching}><RefreshCw className="mr-2 h-4 w-4"/>Refresh applications</Button>
                    <Button size="sm" onClick={() => window.location.assign("/warehouse/delivery-partner-payments")}>Open partner settlements</Button>
                  </div>
                </div>
              </div>
              <p className="text-xs text-muted-foreground">Direct account creation or invitation is not available in the current backend. Partners must submit the facility membership application first; this page handles approval and ongoing membership management.</p>
            </div>
            : <div className="overflow-x-auto"><table className="w-full min-w-[980px] text-sm">
              <thead className="bg-muted/50 text-left text-xs"><tr><th className="p-3">Delivery partner</th><th className="p-3">Vehicle</th><th className="p-3">Capacity</th><th className="p-3">Verification</th><th className="p-3">Availability</th><th className="p-3">Membership</th><th className="p-3">Actions</th></tr></thead>
              <tbody>{visible.map((partner: any) => <tr key={partner.id} className="border-t">
                <td className="p-3"><p className="font-semibold">{partner.name}</p><p className="text-xs text-muted-foreground">{partner.phone || partner.email || "Contact not available"}</p></td>
                <td className="p-3">{partner.vehicleType || "—"}<p className="text-xs text-muted-foreground">{partner.vehicleNumber || "—"}</p></td>
                <td className="p-3">{partner.capacity ? partner.capacity + " kg" : "—"}</td>
                <td className="p-3"><Badge variant={partner.isVerified ? "success" : "warning"}>{partner.isVerified ? "Verified" : "Not verified"}</Badge></td>
                <td className="p-3"><Badge variant={partner.isAvailable ? "success" : "secondary"}>{partner.isAvailable ? "Available" : "Unavailable"}</Badge></td>
                <td className="p-3"><Badge variant={partner.status === "approved" ? "success" : partner.status === "pending" ? "warning" : "secondary"}>{String(partner.status || "pending").replace(/_/g, " ")}</Badge></td>
                <td className="p-3"><div className="flex flex-wrap gap-2">
                  {partner.status === "pending" && <>
                    <Button size="sm" disabled={reviewMutation.isPending || !partner.isVerified} onClick={() => reviewMutation.mutate({ applicationId: partner.id, decision: "approve" })}><UserCheck className="mr-1 h-4 w-4"/>Approve</Button>
                    <Button size="sm" variant="outline" disabled={reviewMutation.isPending} onClick={() => reviewMutation.mutate({ applicationId: partner.id, decision: "reject" })}>Reject</Button>
                  </>}
                  {partner.status === "approved" && <>
                    <Button size="sm" variant="outline" onClick={() => { setTransferPartner(partner); setTargetFacility(""); setTargetType("local_hub"); }}><ArrowRightLeft className="mr-1 h-4 w-4"/>Transfer ownership</Button>
                    <Button size="sm" variant="outline" className="text-rose-700" disabled={removeMutation.isPending} onClick={() => { if (window.confirm("Remove this delivery partner from this warehouse? Active assignments must be completed or reassigned first.")) removeMutation.mutate(partner.deliveryPartnerId); }}><UserX className="mr-1 h-4 w-4"/>Remove</Button>
                  </>}
                </div></td>
              </tr>)}</tbody>
            </table></div>}
        </CardContent>
      </Card>

      {transferPartner && <Card className="border-emerald-200">
        <CardHeader><CardTitle className="flex items-center gap-2"><ArrowRightLeft className="h-5 w-5"/>Transfer partner ownership</CardTitle><CardDescription>Moving {transferPartner.name} removes ownership from this warehouse and creates an approved membership at the target facility. Transfer is blocked while active delivery jobs exist.</CardDescription></CardHeader>
        <CardContent className="space-y-3">
          <div className="grid gap-3 sm:grid-cols-2">
            <div><label className="mb-1 block text-sm font-medium">Destination facility type</label><select className="h-10 w-full rounded-md border bg-background px-3 text-sm" value={targetType} onChange={(event) => { setTargetType(event.target.value); setTargetFacility(""); }}><option value="local_hub">Local Hub</option><option value="warehouse">Warehouse</option></select></div>
            <div><label className="mb-1 block text-sm font-medium">Destination facility</label><select className="h-10 w-full rounded-md border bg-background px-3 text-sm" value={targetFacility} onChange={(event) => setTargetFacility(event.target.value)}><option value="">Select destination facility</option>{targetOptions.map((facility: any) => <option key={facility.id} value={facility.id}>{facility.name} {facility.district ? "· " + facility.district : ""}</option>)}</select></div>
          </div>
          {directoryQuery.isLoading ? <p className="text-xs text-muted-foreground">Loading active facilities…</p> : directoryQuery.isError ? <p className="text-xs text-rose-700">Could not load transfer destinations.</p> : null}
          <div className="flex justify-end gap-2"><Button variant="outline" onClick={() => setTransferPartner(null)}>Cancel</Button><Button disabled={!targetFacility || transferMutation.isPending} onClick={() => transferMutation.mutate()}><ShieldCheck className="mr-2 h-4 w-4"/>Confirm ownership transfer</Button></div>
        </CardContent>
      </Card>}
    </div>
  );
}
