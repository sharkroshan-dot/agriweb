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
  const [statusFilter, setStatusFilter] = useState("all");
  const [newlyCreatedPartnerId, setNewlyCreatedPartnerId] = useState("");
  const [transferPartner, setTransferPartner] = useState<any>(null);
  const [targetFacility, setTargetFacility] = useState("");
  const [targetType, setTargetType] = useState("local_hub");
  const [onboardingMode, setOnboardingMode] = useState<"new" | "existing">("new");
  const [existingQuery, setExistingQuery] = useState("");
  const [existingResults, setExistingResults] = useState<any[]>([]);
  const [createdAccount, setCreatedAccount] = useState<any>(null);
  const [newPartner, setNewPartner] = useState<any>({
    firstName: "", lastName: "", phone: "", email: "", username: "", password: "", confirmPassword: "",
    address: "", emergencyContact: "", dateOfBirth: "", identityType: "", identityNumber: "",
    drivingLicenseNumber: "", drivingLicenseExpiry: "", vehicleType: "two_wheeler",
    vehicleNumber: "", vehicleModel: "", vehicleYear: "", fuelType: "petrol",
    capacity: "25", insuranceNumber: "", insuranceExpiry: "",
  });
  const setPartnerField = (key: string, value: string) => setNewPartner((current: any) => ({ ...current, [key]: value }));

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
  const visible = useMemo(() => applications.filter((partner: any) => {
    const matchesSearch = [partner.name, partner.partnerCode, partner.phone, partner.email, partner.vehicleType, partner.vehicleNumber, partner.status]
      .join(" ").toLowerCase().includes(search.toLowerCase());
    return matchesSearch && (statusFilter === "all" || partner.status === statusFilter);
  }), [applications, search, statusFilter]);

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


  const createPartnerMutation = useMutation({
    mutationFn: () => api.post("/warehouse/me/delivery-partners/create", {
      ...newPartner,
      vehicleYear: newPartner.vehicleYear ? Number(newPartner.vehicleYear) : null,
      capacity: Number(newPartner.capacity),
    }),
    onSuccess: (response: any) => {
      const data = unwrap(response);
      setCreatedAccount(data);
      setNewlyCreatedPartnerId(data.deliveryPartnerId || "");
      setNewPartner((current: any) => ({ ...current, password: "", confirmPassword: "" }));
      toast.success(data.message || "Delivery partner account created");
      refresh();
    },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not create delivery partner"),
  });
  const searchExistingMutation = useMutation({
    mutationFn: async () => unwrap(await api.get("/warehouse/me/delivery-partners/search-existing", { params: { q: existingQuery.trim() } })),
    onSuccess: (data: any) => setExistingResults(data.partners || []),
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Partner search failed"),
  });
  const addExistingMutation = useMutation({
    mutationFn: (identifier: string) => api.post("/warehouse/me/delivery-partners/add-existing", { identifier }),
    onSuccess: (response: any) => { toast.success(unwrap(response).message || "Existing partner added"); setExistingResults([]); setExistingQuery(""); refresh(); },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not add existing partner"),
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


      <Card>
        <CardHeader className="border-b">
          <CardTitle>Register or add a delivery partner</CardTitle>
          <CardDescription>Create a new Delivery Partner login or connect an existing AgriConnect Delivery Partner account to this warehouse.</CardDescription>
          <div className="flex flex-wrap gap-2 pt-2">
            <Button type="button" variant={onboardingMode === "new" ? "default" : "outline"} onClick={() => setOnboardingMode("new")}> <Users className="mr-2 h-4 w-4"/>Create New Partner</Button>
            <Button type="button" variant={onboardingMode === "existing" ? "default" : "outline"} onClick={() => setOnboardingMode("existing")}><Search className="mr-2 h-4 w-4"/>Add Existing Partner</Button>
          </div>
        </CardHeader>
        <CardContent className="space-y-4 p-4 sm:p-6">
          {createdAccount && <div className="rounded-lg border border-emerald-200 bg-emerald-50 p-4 text-sm text-emerald-950">
            <p className="font-semibold">Delivery Partner account created</p>
            <p className="mt-1">Partner ID: <strong>{createdAccount.partnerCode || "Assigned"}</strong> · Login ID: <strong>{createdAccount.username}</strong></p>
            <p className="mt-1">Membership: Pending · Mobile verification: {createdAccount.otpSent ? "OTP sent" : "OTP delivery could not be confirmed"} · KYC: Pending</p>
            <p className="mt-2 text-xs">The password you entered is stored securely as a hash and is not displayed again. The partner must verify their mobile and complete KYC before approval and delivery assignment.</p>
            <Button type="button" size="sm" variant="outline" className="mt-3" onClick={() => setCreatedAccount(null)}>Dismiss</Button>
          </div>}
          {onboardingMode === "new" ? <form className="space-y-5" onSubmit={(event) => { event.preventDefault(); if (newPartner.password !== newPartner.confirmPassword) { toast.error("Password and confirm password do not match"); return; } createPartnerMutation.mutate(); }}>
            <section className="space-y-3">
              <h3 className="font-semibold">1. Personal information</h3>
              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                {[
                  ["firstName","First name","text"],["lastName","Last name","text"],["phone","Mobile number (+91…)","tel"],
                  ["email","Email address","email"],["dateOfBirth","Date of birth","date"],["emergencyContact","Emergency contact","tel"],
                ].map(([key,label,type]) => <label key={key} className="space-y-1 text-sm"><span className="font-medium">{label}</span><Input type={type} required={["firstName","lastName","phone","email"].includes(key)} value={newPartner[key]} onChange={(e) => setPartnerField(key,e.target.value)} /></label>)}
                <label className="space-y-1 text-sm sm:col-span-2 lg:col-span-3"><span className="font-medium">Residential address</span><Input required minLength={5} value={newPartner.address} onChange={(e) => setPartnerField("address",e.target.value)} placeholder="Door no., street, area, city, state, PIN code"/></label>
              </div>
            </section>
            <section className="space-y-3 border-t pt-4">
              <h3 className="font-semibold">2. Identity and driving licence details</h3>
              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                <label className="space-y-1 text-sm"><span className="font-medium">Identity document</span><select className="h-10 w-full rounded-md border bg-background px-3" value={newPartner.identityType} onChange={(e) => setPartnerField("identityType",e.target.value)}><option value="">Select document</option><option value="aadhaar">Aadhaar</option><option value="pan">PAN</option><option value="voter_id">Voter ID</option><option value="passport">Passport</option></select></label>
                {[["identityNumber","Identity document number"],["drivingLicenseNumber","Driving licence number"]].map(([key,label]) => <label key={key} className="space-y-1 text-sm"><span className="font-medium">{label}</span><Input value={newPartner[key]} onChange={(e) => setPartnerField(key,e.target.value)}/></label>)}
                <label className="space-y-1 text-sm"><span className="font-medium">Driving licence expiry</span><Input type="date" value={newPartner.drivingLicenseExpiry} onChange={(e) => setPartnerField("drivingLicenseExpiry",e.target.value)}/></label>
              </div>
              <p className="text-xs text-muted-foreground">Entering document details does not verify identity. Upload and official KYC verification must be completed through the KYC process.</p>
            </section>
            <section className="space-y-3 border-t pt-4">
              <h3 className="font-semibold">3. Vehicle information</h3>
              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                <label className="space-y-1 text-sm"><span className="font-medium">Vehicle type</span><select className="h-10 w-full rounded-md border bg-background px-3" value={newPartner.vehicleType} onChange={(e) => setPartnerField("vehicleType",e.target.value)}><option value="two_wheeler">Two wheeler</option><option value="three_wheeler">Three wheeler</option><option value="four_wheeler">Four wheeler</option><option value="mini_truck">Mini truck</option><option value="truck">Truck</option></select></label>
                <label className="space-y-1 text-sm"><span className="font-medium">Vehicle registration number</span><Input required value={newPartner.vehicleNumber} onChange={(e) => setPartnerField("vehicleNumber",e.target.value.toUpperCase())}/></label>
                <label className="space-y-1 text-sm"><span className="font-medium">Vehicle model</span><Input value={newPartner.vehicleModel} onChange={(e) => setPartnerField("vehicleModel",e.target.value)}/></label>
                <label className="space-y-1 text-sm"><span className="font-medium">Manufacturing year</span><Input type="number" min="1980" max="2100" value={newPartner.vehicleYear} onChange={(e) => setPartnerField("vehicleYear",e.target.value)}/></label>
                <label className="space-y-1 text-sm"><span className="font-medium">Fuel type</span><select className="h-10 w-full rounded-md border bg-background px-3" value={newPartner.fuelType} onChange={(e) => setPartnerField("fuelType",e.target.value)}><option value="petrol">Petrol</option><option value="diesel">Diesel</option><option value="electric">Electric</option><option value="cng">CNG</option><option value="other">Other</option></select></label>
                <label className="space-y-1 text-sm"><span className="font-medium">Maximum load capacity (kg)</span><Input type="number" min="1" max="5000" required value={newPartner.capacity} onChange={(e) => setPartnerField("capacity",e.target.value)}/></label>
                <label className="space-y-1 text-sm"><span className="font-medium">Vehicle insurance number</span><Input value={newPartner.insuranceNumber} onChange={(e) => setPartnerField("insuranceNumber",e.target.value)}/></label>
                <label className="space-y-1 text-sm"><span className="font-medium">Insurance expiry</span><Input type="date" value={newPartner.insuranceExpiry} onChange={(e) => setPartnerField("insuranceExpiry",e.target.value)}/></label>
              </div>
            </section>
            <section className="space-y-3 border-t pt-4">
              <h3 className="font-semibold">4. Login credentials</h3>
              <div className="grid gap-3 sm:grid-cols-2">
                <label className="space-y-1 text-sm"><span className="font-medium">Login ID / username</span><Input required minLength={4} pattern="[A-Za-z0-9_.-]+" value={newPartner.username} onChange={(e) => setPartnerField("username",e.target.value.toLowerCase())} placeholder="e.g. dp_rajesh01"/></label>
                <label className="space-y-1 text-sm"><span className="font-medium">Initial password</span><Input type="password" required minLength={8} value={newPartner.password} onChange={(e) => setPartnerField("password",e.target.value)} placeholder="Use uppercase, lowercase, number and symbol"/></label><label className="space-y-1 text-sm"><span className="font-medium">Confirm password</span><Input type="password" required minLength={8} value={newPartner.confirmPassword} onChange={(e) => setPartnerField("confirmPassword",e.target.value)}/></label>
              </div>
              <p className="text-xs text-muted-foreground">The password is securely hashed. Give the initial password directly to the partner through a secure channel and ask them to change it after their first sign-in.</p>
            </section>
            <div className="flex flex-wrap justify-end gap-2 border-t pt-4">
              <Button type="button" variant="outline" onClick={() => setNewPartner({firstName:"",lastName:"",phone:"",email:"",username:"",password:"",confirmPassword:"",address:"",emergencyContact:"",dateOfBirth:"",identityType:"",identityNumber:"",drivingLicenseNumber:"",drivingLicenseExpiry:"",vehicleType:"two_wheeler",vehicleNumber:"",vehicleModel:"",vehicleYear:"",fuelType:"petrol",capacity:"25",insuranceNumber:"",insuranceExpiry:""})}>Clear form</Button>
              <Button type="submit" disabled={createPartnerMutation.isPending}>{createPartnerMutation.isPending ? "Creating account…" : "Create Delivery Partner Account"}</Button>
            </div>
          </form> : <div className="space-y-4">
            <div className="flex flex-col gap-2 sm:flex-row"><Input value={existingQuery} onChange={(e) => setExistingQuery(e.target.value)} placeholder="Search by registered mobile, email or login ID" onKeyDown={(e) => { if(e.key === "Enter"){e.preventDefault(); if(existingQuery.trim().length>=3) searchExistingMutation.mutate();}}}/><Button type="button" disabled={existingQuery.trim().length<3 || searchExistingMutation.isPending} onClick={() => searchExistingMutation.mutate()}><Search className="mr-2 h-4 w-4"/>Search account</Button></div>
            {existingResults.length === 0 ? <p className="rounded-lg border border-dashed p-6 text-center text-sm text-muted-foreground">Search for an existing AgriConnect Delivery Partner account. Accounts owned by another facility cannot be added directly.</p> : <div className="space-y-2">{existingResults.map((partner: any) => <div key={partner.deliveryPartnerId} className="flex flex-col justify-between gap-3 rounded-lg border p-3 sm:flex-row sm:items-center"><div><p className="font-semibold">{partner.name || "Delivery Partner"} <span className="text-xs text-muted-foreground">{partner.partnerCode}</span></p><p className="text-xs text-muted-foreground">{partner.phone} · {partner.email} · {partner.vehicleType} · {partner.vehicleNumber}</p><p className="mt-1 text-xs">{partner.isVerified ? "Identity/profile verified" : "Verification pending"}{partner.ownedByAnotherFacility ? " · Already owned by another facility" : ""}{partner.alreadyInThisWarehouse ? " · Already assigned here" : ""}</p></div><Button size="sm" disabled={partner.ownedByAnotherFacility || partner.alreadyInThisWarehouse || addExistingMutation.isPending} onClick={() => addExistingMutation.mutate(partner.phone || partner.email || partner.username)}>Add to this warehouse</Button></div>)}</div>}
          </div>}
        </CardContent>
      </Card>
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
        {[
          ["All partners", counts.all ?? applications.length],
          ["Pending review", counts.pending ?? applications.filter((x: any) => x.status === "pending").length],
          ["Approved", counts.approved ?? applications.filter((x: any) => x.status === "approved").length],
          ["Rejected", counts.rejected ?? applications.filter((x: any) => x.status === "rejected").length],
          ["Removed", counts.revoked ?? applications.filter((x: any) => x.status === "revoked").length],
        ].map(([label, value]: any) => <Card key={label}><CardContent className="p-4"><p className="text-xs text-muted-foreground">{label}</p><p className="mt-1 text-2xl font-bold tabular-nums">{partnersQuery.isError ? "—" : value}</p></CardContent></Card>)}
      </div>

      <Card>
        <CardHeader className="border-b">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div><CardTitle className="flex items-center gap-2"><Users className="h-5 w-5"/>Partner applications and members</CardTitle><CardDescription>Only verified delivery partners can be approved. One delivery partner can be owned by one facility at a time.</CardDescription></div>
            <div className="flex w-full flex-col gap-2 sm:w-auto sm:flex-row">
              <div className="relative w-full sm:w-64"><Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground"/><Input className="pl-9" placeholder="Search name, Partner ID, phone…" value={search} onChange={(event) => setSearch(event.target.value)}/></div>
              <select aria-label="Filter partners by membership status" className="h-10 rounded-md border bg-background px-3 text-sm" value={statusFilter} onChange={(event) => setStatusFilter(event.target.value)}>
                <option value="all">All statuses</option><option value="pending">Pending review</option><option value="approved">Approved</option><option value="rejected">Rejected</option><option value="revoked">Removed</option>
              </select>
            </div>
          </div>
        </CardHeader>
        <CardContent className="p-0">
          {partnersQuery.isLoading ? <p className="py-12 text-center text-sm text-muted-foreground">Loading delivery partners…</p>
            : partnersQuery.isError ? <p className="p-6 text-sm text-rose-700">Could not load warehouse delivery partners. Check the backend connection and refresh.</p>
            : visible.length === 0 && applications.length === 0 ? <div className="space-y-5 p-6 sm:p-8">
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
              <p className="text-xs text-muted-foreground">Use the registration panel above to create a new account or add an existing account. New memberships remain pending until mobile verification and KYC are complete.</p>
            </div>
            : visible.length === 0 ? <div className="p-10 text-center text-sm text-muted-foreground">No partners match this search or status filter. Change the filter or search term.</div>
            : <div className="overflow-x-auto"><table className="w-full min-w-[1080px] text-sm">
              <thead className="bg-muted/50 text-left text-xs"><tr><th className="p-3">Delivery partner</th><th className="p-3">Vehicle</th><th className="p-3">Capacity</th><th className="p-3">Verification</th><th className="p-3">Availability</th><th className="p-3">Membership</th><th className="p-3">Joined</th><th className="p-3">Actions</th></tr></thead>
              <tbody>{visible.map((partner: any) => <tr key={partner.id} className={"border-t " + (partner.deliveryPartnerId === newlyCreatedPartnerId ? "bg-emerald-50/70 dark:bg-emerald-950/20" : "")}>
                <td className="p-3"><div className="flex items-center gap-2"><p className="font-semibold">{partner.name}</p>{partner.deliveryPartnerId === newlyCreatedPartnerId && <Badge variant="success">Just added</Badge>}</div><p className="text-xs text-muted-foreground">{partner.partnerCode || "Partner ID pending"} · {partner.phone || partner.email || "Contact not available"}</p></td>
                <td className="p-3">{partner.vehicleType || "—"}<p className="text-xs text-muted-foreground">{partner.vehicleNumber || "—"}</p></td>
                <td className="p-3">{partner.capacity ? partner.capacity + " kg" : "—"}</td>
                <td className="p-3"><Badge variant={partner.isVerified ? "success" : "warning"}>{partner.isVerified ? "Verified" : "Not verified"}</Badge></td>
                <td className="p-3"><Badge variant={partner.isAvailable ? "success" : "secondary"}>{partner.isAvailable ? "Available" : "Unavailable"}</Badge></td>
                <td className="p-3"><Badge variant={partner.status === "approved" ? "success" : partner.status === "pending" ? "warning" : "secondary"}>{String(partner.status || "pending").replace(/_/g, " ")}</Badge></td>
                <td className="p-3 text-xs text-muted-foreground">{partner.createdAt ? new Date(partner.createdAt).toLocaleDateString("en-IN") : "—"}</td>
                <td className="p-3"><div className="flex flex-wrap gap-2">
                  {partner.status === "pending" && <>
                    <Button size="sm" disabled={reviewMutation.isPending || !partner.isVerified} onClick={() => reviewMutation.mutate({ applicationId: partner.id, decision: "approve" })}><UserCheck className="mr-1 h-4 w-4"/>Approve</Button>
                    <Button size="sm" variant="outline" disabled={reviewMutation.isPending} onClick={() => reviewMutation.mutate({ applicationId: partner.id, decision: "reject" })}>Reject</Button>
                  </>}
                  {partner.status === "approved" && <Button size="sm" variant="outline" onClick={() => { setTransferPartner(partner); setTargetFacility(""); setTargetType("local_hub"); }}><ArrowRightLeft className="mr-1 h-4 w-4"/>Transfer</Button>}
                  {["pending", "approved", "rejected"].includes(partner.status) && <Button size="sm" variant="outline" className="text-rose-700" disabled={removeMutation.isPending} onClick={() => { const warning = partner.status === "approved" ? "Remove this partner from your warehouse? Active deliveries must be completed or reassigned first. Their AgriConnect account will not be deleted." : "Remove this pending/rejected membership from your warehouse? Their AgriConnect account will not be deleted."; if (window.confirm(warning)) removeMutation.mutate(partner.deliveryPartnerId); }}><UserX className="mr-1 h-4 w-4"/>Remove</Button>}
                  {partner.status === "revoked" && <span className="text-xs text-muted-foreground">No longer assigned to this warehouse</span>}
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
