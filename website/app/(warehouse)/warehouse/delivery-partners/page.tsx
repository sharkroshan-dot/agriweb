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

export function DeliveryPartnerManagementPage() {
  const { data: session } = useSession();
  const accessToken = (session as any)?.accessToken;
  const isLocalHub = (session?.user as any)?.facilityType === "local_hub";
  const facilityLabel = isLocalHub ? "Local Hub" : "Main Warehouse";
  const partnerListEndpoint = isLocalHub ? "/hub/me/delivery-partners" : "/warehouse/me/delivery-partners";
  const partnerCreateEndpoint = "/facility/me/delivery-partners/create";
  const partnerSearchEndpoint = "/facility/me/delivery-partners/search-existing";
  const partnerAddEndpoint = "/facility/me/delivery-partners/add-existing";
  const partnerRemoveEndpoint = isLocalHub ? "/hub/me/delivery-partners/" : "/warehouse/me/delivery-partners/";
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
    firstName: "", lastName: "", phone: "", email: "", password: "", confirmPassword: "",
    address: "", emergencyContact: "", dateOfBirth: "", identityType: "", identityNumber: "",
    drivingLicenseNumber: "", drivingLicenseExpiry: "", vehicleType: "two_wheeler",
    vehicleNumber: "", vehicleModel: "", vehicleYear: "", fuelType: "petrol",
    capacity: "25", insuranceNumber: "", insuranceExpiry: "",
  });
  const setPartnerField = (key: string, value: string) => setNewPartner((current: any) => ({ ...current, [key]: value }));

  const partnersQuery = useQuery({
    queryKey: ["facilityDeliveryPartners", (session?.user as any)?.facilityId, (session?.user as any)?.facilityType],
    queryFn: async () => unwrap(await api.get(partnerListEndpoint)),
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

  const refresh = () => queryClient.invalidateQueries({ queryKey: ["facilityDeliveryPartners"] });
  const removeMutation = useMutation({
    mutationFn: (partnerId: string) => api.delete(partnerRemoveEndpoint + partnerId),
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
    mutationFn: () => api.post(partnerCreateEndpoint, {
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
    mutationFn: async () => unwrap(await api.get(partnerSearchEndpoint, { params: { q: existingQuery.trim() } })),
    onSuccess: (data: any) => setExistingResults(data.partners || []),
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Partner search failed"),
  });
  const addExistingMutation = useMutation({
    mutationFn: (identifier: string) => api.post(partnerAddEndpoint, { identifier }),
    onSuccess: (response: any) => { toast.success(unwrap(response).message || "Existing partner added"); setExistingResults([]); setExistingQuery(""); refresh(); },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not add existing partner"),
  });
  const counts = partnersQuery.data?.counts || {};
  const targetOptions = directory.filter((facility: any) => facility.facilityType === targetType);

  return (
    <div className="w-full min-w-0 max-w-none space-y-4">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-start gap-3">
          <div className="mt-1 rounded-xl bg-emerald-100 p-2.5 text-emerald-700"><Users className="h-7 w-7"/></div>
          <div>
            <h1 className="text-2xl font-bold tracking-tight">Delivery Partner Management</h1>
            <p className="mt-1 text-sm text-muted-foreground">Create and manage delivery partners assigned exclusively to this {facilityLabel}.</p>
          </div>
        </div>
        <Button variant="outline" onClick={() => { partnersQuery.refetch(); directoryQuery.refetch(); }} disabled={partnersQuery.isFetching}>
          <RefreshCw className={"mr-2 h-4 w-4 " + (partnersQuery.isFetching ? "animate-spin" : "")}/>Refresh
        </Button>
      </header>

      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {[
          {label:"Total Partners",value:counts.all ?? applications.filter((x:any)=>x.status!=="revoked").length,icon:Users,tone:"bg-emerald-100 text-emerald-700"},
          {label:"Assigned",value:counts.approved ?? applications.filter((x:any)=>x.status==="approved").length,icon:UserCheck,tone:"bg-blue-100 text-blue-700"},
          {label:"Verification Pending",value:applications.filter((x:any)=>x.status==="approved"&&!x.isVerified).length,icon:ShieldCheck,tone:"bg-amber-100 text-amber-700"},
          {label:"Available",value:applications.filter((x:any)=>x.status==="approved"&&x.isVerified&&x.isAvailable).length,icon:Truck,tone:"bg-green-100 text-green-700"},
        ].map((item:any)=> <Card key={item.label}><CardContent className="flex items-center gap-4 p-4">
          <div className={"rounded-full p-3 "+item.tone}><item.icon className="h-6 w-6"/></div>
          <div><p className="text-sm text-muted-foreground">{item.label}</p><p className="text-2xl font-bold tabular-nums">{partnersQuery.isError?"—":item.value}</p></div>
        </CardContent></Card>)}
      </div>

      <Card>
        <CardHeader className="border-b bg-emerald-50/50 py-3 dark:bg-emerald-950/15">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-3">
              <div className="rounded-full bg-emerald-600 p-2 text-white"><Users className="h-5 w-5"/></div>
              <div><CardTitle className="text-base">Create Delivery Partner Account</CardTitle><CardDescription className="mt-1">Enter partner details. The account is assigned to this {facilityLabel} immediately; delivery assignments unlock after mobile verification and KYC.</CardDescription></div>
            </div>
            <Button type="button" size="sm" variant={onboardingMode==="existing"?"default":"outline"} onClick={()=>setOnboardingMode(onboardingMode==="existing"?"new":"existing")}>
              <Search className="mr-2 h-4 w-4"/>{onboardingMode==="existing"?"Create New Partner":"Add Existing Partner"}
            </Button>
          </div>
        </CardHeader>
        <CardContent className="p-4">
          {createdAccount && <div className="mb-4 rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-950">
            <div className="flex flex-wrap items-start justify-between gap-2">
              <div><p className="font-semibold">Delivery Partner account created and assigned</p>
                <p className="mt-1">Partner ID: <strong>{createdAccount.partnerCode||"Assigned"}</strong> · Login using the registered mobile number or email address.</p>
                <p className="mt-1 text-xs">Mobile verification: {createdAccount.otpSent?"OTP sent":"OTP delivery could not be confirmed"} · KYC: Pending · {facilityLabel} membership: Assigned</p>
                <p className="mt-1 text-xs">The password is securely hashed and is not displayed again. Share the initial password securely with the partner.</p>
              </div>
              <Button size="sm" variant="ghost" onClick={()=>setCreatedAccount(null)}>Dismiss</Button>
            </div>
          </div>}

          {onboardingMode==="new" ? <form className="space-y-3" onSubmit={(event)=>{event.preventDefault();if(newPartner.password!==newPartner.confirmPassword){toast.error("Password and confirm password do not match");return;}createPartnerMutation.mutate();}}>
            <div className="grid gap-x-4 gap-y-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-5">
              {[
                ["firstName","First Name","text",true],["lastName","Last Name","text",true],["phone","Mobile Number (+91)","tel",true],["email","Email Address","email",true],
                ["password","Temporary Password","password",true],["confirmPassword","Confirm Password","password",true],
              ].map(([key,label,type,required]:any)=><label key={key} className="min-w-0 space-y-1 text-sm"><span className="font-medium">{label}{required&&<span className="text-rose-600"> *</span>}</span><Input type={type} required={required} minLength={key==="password"||key==="confirmPassword"?8:undefined} autoComplete={key==="password"||key==="confirmPassword"?"new-password":undefined} value={newPartner[key]} onChange={e=>setPartnerField(key,e.target.value)} placeholder={label}/></label>)}
              <label className="min-w-0 space-y-1 text-sm"><span className="font-medium">Vehicle Type <span className="text-rose-600">*</span></span><select required className="h-10 w-full rounded-md border bg-background px-3 text-sm" value={newPartner.vehicleType} onChange={e=>setPartnerField("vehicleType",e.target.value)}><option value="two_wheeler">Two-wheeler</option><option value="three_wheeler">Three-wheeler</option><option value="four_wheeler">Four-wheeler</option><option value="mini_truck">Mini truck</option><option value="truck">Truck</option></select></label>
              <label className="min-w-0 space-y-1 text-sm"><span className="font-medium">Vehicle Registration Number <span className="text-rose-600">*</span></span><Input required value={newPartner.vehicleNumber} onChange={e=>setPartnerField("vehicleNumber",e.target.value.toUpperCase())} placeholder="TN 45 AB 1234"/></label>
              <label className="min-w-0 space-y-1 text-sm"><span className="font-medium">Vehicle Model</span><Input value={newPartner.vehicleModel} onChange={e=>setPartnerField("vehicleModel",e.target.value)} placeholder="Enter model"/></label>
              <label className="min-w-0 space-y-1 text-sm"><span className="font-medium">Load Capacity (kg) <span className="text-rose-600">*</span></span><Input type="number" min="1" max="5000" required value={newPartner.capacity} onChange={e=>setPartnerField("capacity",e.target.value)} placeholder="e.g. 100"/></label>
              <label className="min-w-0 space-y-1 text-sm"><span className="font-medium">Fuel Type</span><select className="h-10 w-full rounded-md border bg-background px-3 text-sm" value={newPartner.fuelType} onChange={e=>setPartnerField("fuelType",e.target.value)}><option value="petrol">Petrol</option><option value="diesel">Diesel</option><option value="electric">Electric</option><option value="cng">CNG</option><option value="other">Other</option></select></label>
              <label className="min-w-0 space-y-1 text-sm"><span className="font-medium">Address <span className="text-rose-600">*</span></span><Input required minLength={5} value={newPartner.address} onChange={e=>setPartnerField("address",e.target.value)} placeholder="Complete address"/></label>
              <label className="min-w-0 space-y-1 text-sm"><span className="font-medium">Emergency Contact</span><Input type="tel" value={newPartner.emergencyContact} onChange={e=>setPartnerField("emergencyContact",e.target.value)} placeholder="Contact number"/></label>
              <label className="min-w-0 space-y-1 text-sm"><span className="font-medium">Identity Document Type <span className="text-rose-600">*</span></span><select required className="h-10 w-full rounded-md border bg-background px-3 text-sm" value={newPartner.identityType} onChange={e=>setPartnerField("identityType",e.target.value)}><option value="">Select document type</option><option value="aadhaar">Aadhaar</option><option value="pan">PAN</option><option value="voter_id">Voter ID</option><option value="passport">Passport</option></select></label>
              <label className="min-w-0 space-y-1 text-sm"><span className="font-medium">Identity Document Number <span className="text-rose-600">*</span></span><Input required value={newPartner.identityNumber} onChange={e=>setPartnerField("identityNumber",e.target.value)} placeholder="Enter document number"/></label>
              <label className="min-w-0 space-y-1 text-sm"><span className="font-medium">Date of Birth</span><Input type="date" value={newPartner.dateOfBirth} onChange={e=>setPartnerField("dateOfBirth",e.target.value)}/></label>
              <label className="min-w-0 space-y-1 text-sm"><span className="font-medium">Driving Licence Number</span><Input value={newPartner.drivingLicenseNumber} onChange={e=>setPartnerField("drivingLicenseNumber",e.target.value)} placeholder="Licence number"/></label>
              <label className="min-w-0 space-y-1 text-sm"><span className="font-medium">Driving Licence Expiry</span><Input type="date" value={newPartner.drivingLicenseExpiry} onChange={e=>setPartnerField("drivingLicenseExpiry",e.target.value)}/></label>
              <label className="min-w-0 space-y-1 text-sm"><span className="font-medium">Vehicle Year</span><Input type="number" min="1980" max="2100" value={newPartner.vehicleYear} onChange={e=>setPartnerField("vehicleYear",e.target.value)} placeholder="Year"/></label>
              <label className="min-w-0 space-y-1 text-sm"><span className="font-medium">Insurance Number</span><Input value={newPartner.insuranceNumber} onChange={e=>setPartnerField("insuranceNumber",e.target.value)} placeholder="Insurance policy number"/></label>
              <label className="min-w-0 space-y-1 text-sm"><span className="font-medium">Insurance Expiry</span><Input type="date" value={newPartner.insuranceExpiry} onChange={e=>setPartnerField("insuranceExpiry",e.target.value)}/></label>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-3 border-t pt-3">
              <p className="max-w-2xl text-xs text-muted-foreground">Identity details are collected for KYC. Entering them does not mean the partner is verified. Verification must be completed before delivery assignment.</p>
              <div className="flex gap-2">
                <Button type="button" variant="outline" onClick={()=>setNewPartner({firstName:"",lastName:"",phone:"",email:"",password:"",confirmPassword:"",address:"",emergencyContact:"",dateOfBirth:"",identityType:"",identityNumber:"",drivingLicenseNumber:"",drivingLicenseExpiry:"",vehicleType:"two_wheeler",vehicleNumber:"",vehicleModel:"",vehicleYear:"",fuelType:"petrol",capacity:"25",insuranceNumber:"",insuranceExpiry:""})}>Clear Form</Button>
                <Button type="submit" disabled={createPartnerMutation.isPending}><Users className="mr-2 h-4 w-4"/>{createPartnerMutation.isPending?"Creating Account…":"Create Partner Account"}</Button>
              </div>
            </div>
          </form> : <div className="space-y-3">
            <div className="flex flex-col gap-2 sm:flex-row"><Input value={existingQuery} onChange={e=>setExistingQuery(e.target.value)} placeholder="Search by registered mobile, email, login ID or Partner ID" onKeyDown={e=>{if(e.key==="Enter"){e.preventDefault();if(existingQuery.trim().length>=3)searchExistingMutation.mutate();}}}/><Button type="button" disabled={existingQuery.trim().length<3||searchExistingMutation.isPending} onClick={()=>searchExistingMutation.mutate()}><Search className="mr-2 h-4 w-4"/>Search Partner</Button></div>
            {existingResults.length===0?<p className="rounded-lg border border-dashed p-5 text-center text-sm text-muted-foreground">Search for an existing AgriConnect Delivery Partner. A partner assigned to another facility must go through the ownership-transfer process.</p>:<div className="space-y-2">{existingResults.map((partner:any)=><div key={partner.deliveryPartnerId} className="flex flex-col justify-between gap-3 rounded-lg border p-3 sm:flex-row sm:items-center"><div><p className="font-semibold">{partner.name||"Delivery Partner"} <span className="text-xs text-muted-foreground">{partner.partnerCode}</span></p><p className="text-xs text-muted-foreground">{partner.phone} · {partner.email} · {partner.vehicleType} · {partner.vehicleNumber}</p><p className="mt-1 text-xs">{partner.isVerified?"Verified":"Verification pending"}{partner.ownedByAnotherFacility?" · Owned by another facility":""}{partner.alreadyInThisWarehouse?" · Already assigned here":""}</p></div><Button size="sm" disabled={!partner.isVerified||partner.ownedByAnotherFacility||partner.alreadyInThisWarehouse||addExistingMutation.isPending} onClick={()=>addExistingMutation.mutate(partner.phone||partner.email||partner.username)}>Assign to Warehouse</Button></div>)}</div>}
          </div>}
        </CardContent>
      </Card>

      <Card>
        <CardHeader className="border-b py-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div><CardTitle className="flex items-center gap-2 text-base"><Users className="h-5 w-5"/>{facilityLabel} Delivery Partners</CardTitle><CardDescription>Manage partner profiles, verification, availability and {facilityLabel.toLowerCase()} membership.</CardDescription></div>
            <div className="flex w-full flex-col gap-2 sm:w-auto sm:flex-row">
              <div className="relative w-full sm:w-80"><Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground"/><Input className="pl-9" placeholder="Search name, Partner ID, phone or vehicle" value={search} onChange={e=>setSearch(e.target.value)}/></div>
              <select aria-label="Filter partners" className="h-10 rounded-md border bg-background px-3 text-sm" value={statusFilter} onChange={e=>setStatusFilter(e.target.value)}>
                <option value="all">All partners</option><option value="approved">Assigned</option><option value="revoked">Removed</option><option value="pending">Legacy pending</option>
              </select>
            </div>
          </div>
        </CardHeader>
        <CardContent className="p-0">
          {partnersQuery.isLoading?<p className="py-12 text-center text-sm text-muted-foreground">Loading delivery partners…</p>
          :partnersQuery.isError?<p className="p-6 text-sm text-rose-700">Could not load warehouse delivery partners. Check the backend connection and refresh.</p>
          :visible.length===0?<div className="p-10 text-center"><Truck className="mx-auto mb-2 h-8 w-8 text-muted-foreground"/><p className="font-semibold">{applications.length?"No matching partners":"No delivery partners created yet"}</p><p className="mt-1 text-sm text-muted-foreground">{applications.length?"Change your search or status filter.":"Create a partner account using the form above. The new partner will appear here automatically."}</p></div>
          :<div className="overflow-x-auto"><table className="w-full min-w-[1050px] text-sm">
            <thead className="bg-muted/60 text-left text-xs"><tr><th className="p-3">Partner</th><th className="p-3">Partner ID</th><th className="p-3">Vehicle</th><th className="p-3">Capacity</th><th className="p-3">Verification</th><th className="p-3">Availability</th><th className="p-3">Actions</th></tr></thead>
            <tbody>{visible.map((partner:any)=><tr key={partner.id} className={"border-t "+(partner.deliveryPartnerId===newlyCreatedPartnerId?"bg-emerald-50/70 dark:bg-emerald-950/20":"")}>
              <td className="p-3"><div className="flex items-center gap-2"><span className="flex h-8 w-8 items-center justify-center rounded-full bg-emerald-100 font-semibold text-emerald-700">{(partner.name||"D").charAt(0).toUpperCase()}</span><div><p className="font-semibold">{partner.name||"Delivery Partner"}{partner.deliveryPartnerId===newlyCreatedPartnerId&&<Badge variant="success" className="ml-2">Just added</Badge>}</p><p className="text-xs text-muted-foreground">{partner.phone||partner.email||"Contact not available"}</p></div></div></td>
              <td className="p-3"><Badge variant="secondary">{partner.partnerCode||"ID pending"}</Badge></td>
              <td className="p-3">{String(partner.vehicleType||"—").replace(/_/g," ")}<p className="text-xs text-muted-foreground">{partner.vehicleNumber||"—"}</p></td>
              <td className="p-3">{partner.capacity?partner.capacity+" kg":"—"}</td>
              <td className="p-3"><Badge variant={partner.isVerified?"success":"warning"}>{partner.isVerified?"Verified":"KYC Pending"}</Badge></td>
              <td className="p-3"><Badge variant={partner.isAvailable&&partner.isVerified&&partner.status==="approved"?"success":"secondary"}>{partner.isAvailable&&partner.isVerified&&partner.status==="approved"?"Available":"Unavailable"}</Badge></td>
              <td className="p-3"><div className="flex flex-wrap gap-2">
                {partner.status==="approved"&&<Button size="sm" variant="outline" onClick={()=>{setTransferPartner(partner);setTargetFacility("");setTargetType("local_hub");}}><ArrowRightLeft className="mr-1 h-4 w-4"/>Transfer</Button>}
                {["pending","approved","rejected"].includes(partner.status)&&<Button size="sm" variant="outline" className="text-rose-700 hover:text-rose-800" disabled={removeMutation.isPending} onClick={()=>{const warning=partner.status==="approved"?"Remove this partner from your {facilityLabel}? Active deliveries must be completed or reassigned first. Their AgriConnect login and history will remain.":"Remove this partner membership? Their AgriConnect login and history will remain.";if(window.confirm(warning))removeMutation.mutate(partner.deliveryPartnerId);}}><UserX className="mr-1 h-4 w-4"/>Remove</Button>}
                {partner.status==="revoked"&&<Badge variant="secondary">Removed</Badge>}
              </div></td>
            </tr>)}</tbody>
          </table></div>}
          <div className="border-t bg-blue-50/60 px-4 py-3 text-xs text-slate-700 dark:bg-blue-950/20 dark:text-slate-300"><span className="font-semibold">Important:</span> Removing a partner revokes this warehouse membership only. Their AgriConnect account and historical records are retained. Active deliveries must be completed or reassigned first.</div>
        </CardContent>
      </Card>

      {transferPartner&&<Card className="border-blue-200">
        <CardHeader><CardTitle className="flex items-center gap-2"><ArrowRightLeft className="h-5 w-5"/>Transfer partner ownership</CardTitle><CardDescription>Moving {transferPartner.name} removes ownership from this warehouse and assigns the partner to the destination facility. Active delivery jobs must be completed or reassigned first.</CardDescription></CardHeader>
        <CardContent className="space-y-3">
          <div className="grid gap-3 sm:grid-cols-2">
            <div><label className="mb-1 block text-sm font-medium">Destination facility type</label><select className="h-10 w-full rounded-md border bg-background px-3 text-sm" value={targetType} onChange={e=>{setTargetType(e.target.value);setTargetFacility("");}}><option value="local_hub">Local Hub</option><option value="warehouse">Warehouse</option></select></div>
            <div><label className="mb-1 block text-sm font-medium">Destination facility</label><select className="h-10 w-full rounded-md border bg-background px-3 text-sm" value={targetFacility} onChange={e=>setTargetFacility(e.target.value)}><option value="">Select destination facility</option>{targetOptions.map((facility:any)=><option key={facility.id} value={facility.id}>{facility.name}{facility.district?" · "+facility.district:""}</option>)}</select></div>
          </div>
          {directoryQuery.isLoading?<p className="text-xs text-muted-foreground">Loading active facilities…</p>:directoryQuery.isError?<p className="text-xs text-rose-700">Could not load transfer destinations.</p>:null}
          <div className="flex justify-end gap-2"><Button variant="outline" onClick={()=>setTransferPartner(null)}>Cancel</Button><Button disabled={!targetFacility||transferMutation.isPending} onClick={()=>transferMutation.mutate()}><ShieldCheck className="mr-2 h-4 w-4"/>Confirm Ownership Transfer</Button></div>
        </CardContent>
      </Card>}
    </div>
  );
}


export default function WarehouseDeliveryPartnersPage() { return <DeliveryPartnerManagementPage />; }
