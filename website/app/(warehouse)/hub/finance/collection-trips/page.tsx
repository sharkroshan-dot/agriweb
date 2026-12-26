"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../../../../lib/api/client";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../../../components/ui/card";
import { Button } from "../../../../components/ui/button";
import { Input } from "../../../../components/ui/input";
import { Badge } from "../../../../components/ui/badge";
import toast from "react-hot-toast";

const unwrap=(v:any)=>v?.data?.data??v?.data??v??{};
const money=(v:any)=>new Intl.NumberFormat("en-IN",{style:"currency",currency:"INR"}).format(Number(v||0));

export default function HubCollectionTripPaymentsPage(){
 const qc=useQueryClient();
 const [details,setDetails]=useState<Record<string,{method:string;reference:string;note:string}>>({});
 const query=useQuery({queryKey:["hub-collection-trips"],queryFn:async()=>unwrap(await api.get("/hub/me/finance/collection-trips"))});
 const pay=useMutation({mutationFn:({id,value}:any)=>api.post(`/hub/me/finance/collection-trips/${id}/pay`,{paymentMethod:value.method,paymentReference:value.reference,note:value.note||null}),onSuccess:()=>{toast.success("Transporter payment recorded");qc.invalidateQueries({queryKey:["hub-collection-trips"]})},onError:(e:any)=>toast.error(e?.response?.data?.detail||"Could not record trip payment")});
 return <div className="mx-auto max-w-6xl space-y-6 pb-10"><header><p className="text-sm font-medium text-emerald-700">Local Hub Finance</p><h1 className="mt-1 text-2xl font-bold">Farm Collection Trip Payments</h1><p className="mt-2 text-sm text-muted-foreground">Pay the transporter once per approved and reconciled multi-farmer collection trip. Complete the actual UPI, bank or cash transfer outside AgriConnect, then record its reference here.</p></header>
 <Card><CardHeader><CardTitle>Approved transporter payments</CardTitle><CardDescription>Only trips reconciled by Admin and not yet paid are shown.</CardDescription></CardHeader><CardContent className="space-y-3">{(query.data?.trips||[]).length?(query.data.trips).map((t:any)=><div key={t.id} className="rounded-lg border p-4"><div className="flex flex-wrap items-center justify-between gap-2"><div><p className="font-semibold">{t.vehicleLabel} · {t.transporterName}</p><p className="text-xs text-muted-foreground">{(t.collectionReferences||[]).join(", ")} · {t.totalWeightKg} kg · Actual {t.actualKm} km</p></div><Badge variant="outline">Admin reconciled</Badge></div><p className="mt-2 text-lg font-bold">{money(t.actualCost)}</p><div className="mt-3 grid gap-2 sm:grid-cols-3"><select className="h-10 rounded-md border bg-background px-3 text-sm" value={details[t.id]?.method||"upi"} onChange={e=>setDetails(old=>({...old,[t.id]:{method:e.target.value,reference:old[t.id]?.reference||"",note:old[t.id]?.note||""}}))}><option value="upi">UPI</option><option value="bank_transfer">Bank transfer</option><option value="cash">Cash</option></select><Input placeholder="Payment UTR / reference" value={details[t.id]?.reference||""} onChange={e=>setDetails(old=>({...old,[t.id]:{method:old[t.id]?.method||"upi",reference:e.target.value,note:old[t.id]?.note||""}}))}/><Input placeholder="Note (optional)" value={details[t.id]?.note||""} onChange={e=>setDetails(old=>({...old,[t.id]:{method:old[t.id]?.method||"upi",reference:old[t.id]?.reference||"",note:e.target.value}}))}/></div><Button className="mt-3" disabled={pay.isPending||(details[t.id]?.reference||"").trim().length<3} onClick={()=>pay.mutate({id:t.id,value:details[t.id]})}>Record transporter payment</Button></div>):<p className="py-6 text-center text-sm text-muted-foreground">No reconciled unpaid collection trips are awaiting payment.</p>}</CardContent></Card></div>;
}
