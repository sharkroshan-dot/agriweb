"use client";

import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../../../lib/api/client";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../../../components/ui/card";
import { Button } from "../../../../components/ui/button";
import { Input } from "../../../../components/ui/input";
import { Badge } from "../../../../components/ui/badge";
import { RefreshCw, Truck, Calculator } from "lucide-react";
import toast from "react-hot-toast";

const unwrap = (v: any) => v?.data?.data ?? v?.data ?? v ?? {};
const money = (v: any) => new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR" }).format(Number(v || 0));
const today = () => new Date().toISOString().slice(0, 10);

export default function WarehouseCollectionTripsPage() {
  const qc = useQueryClient();
  const [selected, setSelected] = useState<string[]>([]);
  const [vehicle, setVehicle] = useState("4_wheeler");
  const [km, setKm] = useState("30");
  const [fuel, setFuel] = useState("0");
  const [transporter, setTransporter] = useState("");
  const [date, setDate] = useState(today());
  const [note, setNote] = useState("");
  const [completion, setCompletion] = useState<Record<string, { km: string; fuel: string; amount: string; reference: string }>>({});
  const query = useQuery({ queryKey: ["warehouse-collection-trips"], queryFn: async () => unwrap(await api.get("/warehouse/me/finance/collection-trips")) });
  const data = query.data || {};
  const rate = (data.rates || []).find((r: any) => r.vehicleType === vehicle);
  const jobs = data.availableCollectionJobs || [];
  const selectedJobs = jobs.filter((j: any) => selected.includes(j.id));
  const totalWeight = selectedJobs.reduce((sum: number, j: any) => sum + Number(j.weightKg || 0), 0);
  const extraKm = Math.max(0, Number(km || 0) - Number(rate?.includedKm || 0));
  const calculated = rate ? Math.max(Number(rate.fixedBase || 0) + extraKm * Number(rate.extraKmRate || 0) + Number(fuel || 0), Number(rate.minimumTripCharge || 0)) : 0;
  const allocations = useMemo(() => selectedJobs.map((j: any) => ({ ...j, share: totalWeight > 0 ? calculated * Number(j.weightKg || 0) / totalWeight : 0 })), [selectedJobs, totalWeight, calculated]);
  const create = useMutation({
    mutationFn: () => api.post("/warehouse/me/finance/collection-trips", { collectionJobIds: selected, vehicleType: vehicle, estimatedKm: Number(km), fuelAdjustment: Number(fuel), transporterName: transporter, workDate: date, note: note || null }),
    onSuccess: () => { toast.success("Trip submitted to Admin for approval"); setSelected([]); setTransporter(""); setNote(""); qc.invalidateQueries({ queryKey: ["warehouse-collection-trips"] }); },
    onError: (e: any) => toast.error(e?.response?.data?.detail || e?.message || "Could not create collection trip"),
  });
  const complete = useMutation({ mutationFn: ({ id, values }: any) => api.post(`/warehouse/me/finance/collection-trips/${id}/complete`, { actualKm: Number(values.km), actualFuelAdjustment: Number(values.fuel || 0), actualTransporterAmount: values.amount === "" ? null : Number(values.amount), handoverReference: values.reference || null }), onSuccess: () => { toast.success("Actual trip cost submitted for Admin reconciliation"); qc.invalidateQueries({ queryKey: ["warehouse-collection-trips"] }); }, onError: (e: any) => toast.error(e?.response?.data?.detail || "Could not submit actual trip cost") });
  const toggle = (id: string) => setSelected(old => old.includes(id) ? old.filter(x => x !== id) : [...old, id]);
  return <div className="mx-auto max-w-7xl space-y-6 pb-10">
    <header className="flex flex-wrap items-start justify-between gap-3"><div><p className="text-sm font-medium text-emerald-700">Warehouse Finance</p><h1 className="mt-1 text-2xl font-bold">Farm Collection Trips</h1><p className="mt-2 max-w-3xl text-sm text-muted-foreground">Combine completed farmer collections into one vehicle trip. The estimated cost is split by collected weight and sent to Admin for approval.</p></div><Button variant="outline" onClick={() => query.refetch()} disabled={query.isFetching}><RefreshCw className="mr-2 h-4 w-4"/>Refresh</Button></header>
    <div className="grid gap-5 lg:grid-cols-[1.2fr_0.8fr]">
      <Card><CardHeader><CardTitle>Select completed farmer collections</CardTitle><CardDescription>Choose at least two completed collection jobs. Each job can belong to only one trip.</CardDescription></CardHeader><CardContent className="space-y-3">{jobs.length ? jobs.map((j: any) => <label key={j.id} className="flex cursor-pointer items-center gap-3 rounded-lg border p-3"><input type="checkbox" checked={selected.includes(j.id)} onChange={() => toggle(j.id)}/><span className="min-w-0 flex-1"><span className="block font-medium">{j.farmerName} · {j.productName}</span><span className="block text-xs text-muted-foreground">{j.reference} · {Number(j.weightKg || 0).toLocaleString("en-IN")} kg</span></span><Badge variant="outline">Completed</Badge></label>) : <p className="py-6 text-center text-sm text-muted-foreground">No eligible completed collections are available.</p>}</CardContent></Card>
      <Card><CardHeader><CardTitle className="flex items-center gap-2"><Calculator className="h-5 w-5"/>Trip cost estimate</CardTitle><CardDescription>Rates are controlled by Admin. Fuel adjustment is entered separately.</CardDescription></CardHeader><CardContent className="space-y-3">
        <div className="space-y-1"><label className="text-sm font-medium">Vehicle type</label><select className="h-10 w-full rounded-md border bg-background px-3 text-sm" value={vehicle} onChange={e => setVehicle(e.target.value)}><option value="4_wheeler">4-wheeler</option><option value="6_wheeler">6-wheeler</option></select></div>
        {rate ? <div className="rounded-lg bg-muted/50 p-3 text-sm"><p className="font-semibold">{rate.vehicleLabel}</p><p>Fixed base: {money(rate.fixedBase)} · Included: {rate.includedKm} km</p><p>Extra distance: {money(rate.extraKmRate)}/km · Capacity: {rate.maxCapacityKg} kg</p><p>Minimum trip charge: {money(rate.minimumTripCharge)}</p></div> : <p className="rounded-lg border border-amber-300 p-3 text-sm text-amber-800">Admin has not configured an active rate for this vehicle.</p>}
        <div className="grid grid-cols-2 gap-3"><div className="space-y-1"><label className="text-sm font-medium">Estimated total km</label><Input type="number" min="0.1" step="0.1" value={km} onChange={e => setKm(e.target.value)}/></div><div className="space-y-1"><label className="text-sm font-medium">Fuel adjustment (₹)</label><Input type="number" min="0" step="0.01" value={fuel} onChange={e => setFuel(e.target.value)}/></div></div>
        <div className="space-y-1"><label className="text-sm font-medium">Transporter name</label><Input value={transporter} onChange={e => setTransporter(e.target.value)}/></div>
        <div className="space-y-1"><label className="text-sm font-medium">Trip date</label><Input type="date" value={date} onChange={e => setDate(e.target.value)}/></div>
        <div className="space-y-1"><label className="text-sm font-medium">Note (optional)</label><Input value={note} onChange={e => setNote(e.target.value)}/></div>
        <div className="rounded-lg border p-3"><div className="flex justify-between text-sm"><span>Selected weight</span><strong>{totalWeight.toLocaleString("en-IN")} kg</strong></div><div className="mt-2 flex justify-between text-sm"><span>Extra distance</span><strong>{extraKm.toFixed(1)} km</strong></div><div className="mt-2 flex justify-between text-base"><span>Estimated trip cost</span><strong>{money(calculated)}</strong></div>{rate && totalWeight > Number(rate.maxCapacityKg) && <p className="mt-2 text-sm font-medium text-red-600">Selected weight exceeds vehicle capacity.</p>}</div>
        <div className="space-y-2"><p className="text-sm font-semibold">Estimated farmer shares</p>{allocations.map((a: any) => <div key={a.id} className="flex justify-between text-sm"><span>{a.farmerName} · {a.weightKg} kg</span><strong>{money(a.share)}</strong></div>)}</div>
        <Button className="w-full" disabled={!rate || selected.length < 2 || !transporter.trim() || create.isPending || totalWeight > Number(rate?.maxCapacityKg || 0) || Number(km) <= 0} onClick={() => create.mutate()}><Truck className="mr-2 h-4 w-4"/>{create.isPending ? "Submitting…" : "Submit trip for Admin approval"}</Button>
      </CardContent></Card>
    </div>
    <Card><CardHeader><CardTitle>Created collection trips</CardTitle><CardDescription>Track approval, actual cost reconciliation and Local Hub payment.</CardDescription></CardHeader><CardContent className="space-y-3">{(data.trips || []).length ? data.trips.map((t: any) => <div key={t.id} className="rounded-lg border p-3"><div className="flex flex-wrap items-center justify-between gap-2"><div><p className="font-semibold">{t.vehicleLabel || t.vehicleType} · {t.transporterName}</p><p className="text-xs text-muted-foreground">{(t.collectionReferences || []).join(", ")} · {t.totalWeightKg} kg · {t.estimatedKm} km estimated</p></div><Badge variant={t.status === "reconciled" ? "success" : "outline"}>{String(t.status || "").replaceAll("_", " ")}</Badge></div><div className="mt-2 flex flex-wrap gap-4 text-sm"><span>Estimate: <strong>{money(t.estimatedCost)}</strong></span>{t.actualCost != null && <span>Actual: <strong>{money(t.actualCost)}</strong></span>}<span>Payment: <strong>{t.paymentStatus || "unpaid"}</strong></span></div>{t.recoveryShortfall > 0 && <p className="mt-2 text-sm font-medium text-amber-700">Admin review: unrecovered cost shortfall {money(t.recoveryShortfall)}</p>}{t.status === "approved" && <div className="mt-3 grid gap-2 rounded-lg bg-muted/40 p-3 sm:grid-cols-2"><p className="text-sm font-semibold sm:col-span-2">Submit actual trip details after warehouse handover</p><Input type="number" min="0.1" step="0.1" placeholder="Actual total km" value={completion[t.id]?.km || ""} onChange={e=>setCompletion(old=>({...old,[t.id]:{km:e.target.value,fuel:old[t.id]?.fuel||"0",amount:old[t.id]?.amount||"",reference:old[t.id]?.reference||""}}))}/><Input type="number" min="0" step="0.01" placeholder="Actual fuel adjustment (₹)" value={completion[t.id]?.fuel || "0"} onChange={e=>setCompletion(old=>({...old,[t.id]:{km:old[t.id]?.km||"",fuel:e.target.value,amount:old[t.id]?.amount||"",reference:old[t.id]?.reference||""}}))}/><Input type="number" min="0" step="0.01" placeholder="Actual transporter payment (optional)" value={completion[t.id]?.amount || ""} onChange={e=>setCompletion(old=>({...old,[t.id]:{km:old[t.id]?.km||"",fuel:old[t.id]?.fuel||"0",amount:e.target.value,reference:old[t.id]?.reference||""}}))}/><Input placeholder="Warehouse handover reference" value={completion[t.id]?.reference || ""} onChange={e=>setCompletion(old=>({...old,[t.id]:{km:old[t.id]?.km||"",fuel:old[t.id]?.fuel||"0",amount:old[t.id]?.amount||"",reference:e.target.value}}))}/><Button className="sm:col-span-2" disabled={complete.isPending || Number(completion[t.id]?.km||0)<=0} onClick={()=>complete.mutate({id:t.id,values:completion[t.id]||{km:"",fuel:"0",amount:"",reference:""}})}>Submit actual cost for Admin reconciliation</Button></div>}</div>) : <p className="py-5 text-center text-sm text-muted-foreground">No trips created yet.</p>}</CardContent></Card>
  </div>;
}
