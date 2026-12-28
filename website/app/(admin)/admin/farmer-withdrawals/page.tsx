"use client";

import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../../lib/api/client";
import { Card, CardContent, CardHeader, CardTitle } from "../../../components/ui/card";
import { Button } from "../../../components/ui/button";
import { Input } from "../../../components/ui/input";
import { Badge } from "../../../components/ui/badge";
import toast from "react-hot-toast";

const money=(v:number)=>"₹"+Number(v||0).toLocaleString("en-IN",{minimumFractionDigits:2,maximumFractionDigits:2});
const unwrap=(r:any)=>r?.data?.data??r?.data??r??{};
const statusLabel=(s:string)=>({reservation_processing:"Reserving funds",reservation_reconciliation:"Reservation reconciliation",pending_admin_review:"Pending review",approved:"Approved · unpaid",payout_initiating:"Payout being submitted",payout_unknown:"Payout outcome unknown · reconcile",processing:"Payout processing",payout_failure_processing:"Restoring failed payout",payout_reversal_review:"Payout reversal review",completed:"Paid",rejection_processing:"Returning funds",rejected:"Rejected",failed:"Failed",cancelled:"Cancelled"}[s]||s||"Unknown");
const badgeVariant=(s:string):"success"|"warning"|"destructive"|"secondary"=>s==="completed"?"success":s==="rejected"||s==="failed"||s==="cancelled"?"destructive":["reservation_processing","reservation_reconciliation","pending_admin_review","approved","payout_initiating","payout_unknown","processing","payout_failure_processing","payout_reversal_review","rejection_processing"].includes(s)?"warning":"secondary";

export default function FarmerWithdrawalsPage(){
 const [status,setStatus]=useState("all");
 const [selectedId,setSelectedId]=useState("");
 const [reference,setReference]=useState("");
 const [reason,setReason]=useState("");
 const [search,setSearch]=useState("");
 const qc=useQueryClient();
 const query=useQuery({queryKey:["adminFarmerWithdrawals",status],queryFn:async()=>unwrap(await api.get("/payments/admin/withdrawals",{params:{page:1,limit:100,...(status!=="all"?{status}: {})}})),refetchInterval:30000,retry:1});
 const d=query.data||{};
 const rows=Array.isArray(d.withdrawals)?d.withdrawals:[];
 const selected=rows.find((x:any)=>x.id===selectedId)||null;
 const refresh=()=>qc.invalidateQueries({queryKey:["adminFarmerWithdrawals"]});
 const approve=useMutation({mutationFn:(id:string)=>api.post(`/payments/admin/withdrawals/${id}/approve`),onSuccess:()=>{toast.success("Withdrawal approved. Complete the bank transfer, then record its reference.");refresh();},onError:(e:any)=>toast.error(e?.response?.data?.detail||"Could not approve withdrawal")});
 const reject=useMutation({mutationFn:({id,reason}:{id:string;reason:string})=>api.post(`/payments/admin/withdrawals/${id}/reject`,{reason}),onSuccess:()=>{toast.success("Withdrawal rejected and reserved funds returned to the farmer");setReason("");setSelectedId("");refresh();},onError:(e:any)=>toast.error(e?.response?.data?.detail||"Could not reject withdrawal")});
 const markPaid=useMutation({mutationFn:(id:string)=>api.post(`/payments/admin/withdrawals/${id}/mark-paid`,{reference:reference.trim()}),onSuccess:()=>{toast.success("Farmer withdrawal marked as paid");setReference("");refresh();},onError:(e:any)=>toast.error(e?.response?.data?.detail||"Could not record transfer")});
 const visible=rows.filter((w:any)=>{const term=search.toLowerCase();return !term||[w.user?.name,w.user?.email,w.user?.phone,w.id].some((v:any)=>String(v||"").toLowerCase().includes(term));});
 const pending=rows.filter((w:any)=>w.status==="pending_admin_review");
 const approved=rows.filter((w:any)=>w.status==="approved");
 const completed=rows.filter((w:any)=>w.status==="completed");
 const sum=(list:any[])=>list.reduce((n,w)=>n+Number(w.amount||0),0);
 return <div className="space-y-5 p-4 md:p-6">
  <div className="flex flex-wrap items-start justify-between gap-3"><div><h1 className="text-2xl font-semibold">Farmer Withdrawals</h1><p className="text-sm text-muted-foreground">Review farmer withdrawal requests, approve or reject them, and record actual bank transfers.</p></div><Button variant="outline" onClick={()=>query.refetch()} disabled={query.isFetching}>{query.isFetching?"Refreshing…":"Refresh requests"}</Button></div>
  {query.isError&&<Card className="border-rose-300"><CardContent className="p-4 text-sm text-rose-700">Could not load farmer withdrawals. Check Admin access and the payments API.</CardContent></Card>}
  <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
   {[["Pending requests",pending.length],["Pending amount",money(sum(pending))],["Approved · unpaid",money(sum(approved))],["Successfully paid",money(sum(completed))]].map(([label,value])=><Card key={String(label)}><CardContent className="p-4"><p className="text-sm text-muted-foreground">{label}</p><p className="mt-1 text-2xl font-semibold tabular-nums">{query.isLoading?"Loading…":value}</p></CardContent></Card>)}
  </div>
  <div className="grid gap-4 xl:grid-cols-[minmax(0,1.5fr)_minmax(320px,.8fr)]">
   <Card><CardHeader><CardTitle>Withdrawal requests</CardTitle></CardHeader><CardContent className="space-y-3">
    <div className="flex flex-wrap gap-2"><Input className="min-w-[190px] flex-1" placeholder="Search farmer, phone, email or request ID" value={search} onChange={e=>setSearch(e.target.value)}/><select className="h-10 rounded-md border bg-background px-3 text-sm" value={status} onChange={e=>{setStatus(e.target.value);setSelectedId("");}}><option value="all">All statuses</option><option value="reservation_processing">Reserving funds</option><option value="reservation_reconciliation">Reservation reconciliation</option><option value="pending_admin_review">Pending review</option><option value="approved">Approved · unpaid</option><option value="payout_initiating">Payout being submitted</option><option value="payout_unknown">Payout outcome unknown</option><option value="processing">Processing</option><option value="payout_failure_processing">Restoring failed payout</option><option value="payout_reversal_review">Payout reversal review</option><option value="rejection_processing">Returning funds</option><option value="completed">Paid</option><option value="rejected">Rejected</option><option value="failed">Failed</option><option value="cancelled">Cancelled</option></select></div>
    <div className="overflow-x-auto"><table className="w-full min-w-[680px] text-sm"><thead><tr className="border-b text-left text-muted-foreground"><th className="p-2">Farmer</th><th className="p-2">Requested</th><th className="p-2">Date</th><th className="p-2">Status</th><th className="p-2">Action</th></tr></thead><tbody>{visible.map((w:any)=><tr key={w.id} className="border-b"><td className="p-2"><p className="font-medium">{w.user?.name||"Farmer"}</p><p className="text-xs text-muted-foreground">{w.user?.email||w.user?.phone||w.id}</p></td><td className="p-2 font-semibold">{money(w.amount)}</td><td className="p-2">{w.createdAt?new Date(w.createdAt).toLocaleDateString("en-IN"):"—"}</td><td className="p-2"><Badge variant={badgeVariant(w.status)}>{statusLabel(w.status)}</Badge></td><td className="p-2"><Button size="sm" variant={selectedId===w.id?"default":"outline"} onClick={()=>{setSelectedId(w.id);setReference("");setReason("");}}>Review</Button></td></tr>)}</tbody></table></div>
    {!visible.length&&<p className="py-8 text-center text-sm text-muted-foreground">{query.isLoading?"Loading…":"No farmer withdrawal requests found."}</p>}
   </CardContent></Card>
   <Card className="border-emerald-200"><CardHeader className="bg-emerald-50/60"><CardTitle className="text-base">Withdrawal Operation</CardTitle><p className="text-sm text-muted-foreground">Review the selected request and record payment only after the transfer is completed.</p></CardHeader><CardContent className="space-y-3 p-4">
    {!selected?<p className="rounded-lg border border-dashed p-6 text-center text-sm text-muted-foreground">Select a withdrawal request to review.</p>:<>
     <div><p className="font-semibold">{selected.user?.name||"Farmer"}</p><p className="text-xs text-muted-foreground">{selected.user?.email||"—"} · {selected.user?.phone||"—"}</p><p className="mt-2 text-xs text-muted-foreground">Request ID: {selected.id}</p></div>
     <div className="rounded-lg bg-muted/50 p-3"><p className="text-xs text-muted-foreground">Requested amount</p><p className="text-2xl font-bold">{money(selected.amount)}</p><Badge variant={badgeVariant(selected.status)}>{statusLabel(selected.status)}</Badge></div>
     <div className="rounded-lg border p-3 text-sm"><p className="font-semibold">Farmer beneficiary bank account</p><p>{selected.bankAccount?.accountHolder||selected.bankAccount?.accountHolderName||"—"}</p><p>{selected.bankAccount?.bankName||"Bank name not supplied"}</p><p>Account ending {String(selected.bankAccount?.accountNumber||"").slice(-4)||"—"}</p><p>IFSC: {selected.bankAccount?.ifsc||selected.bankAccount?.ifscCode||"—"}</p><p>UPI: {selected.bankAccount?.upiId||"—"}</p><p className="mt-1 text-xs text-muted-foreground">Verify beneficiary details independently before transferring money.</p></div>
     {selected.status==="pending_admin_review"&&<><Button className="w-full" disabled={approve.isPending} onClick={()=>approve.mutate(selected.id)}>{approve.isPending?"Approving…":"Approve withdrawal"}</Button><label className="block text-sm font-medium">Rejection reason<Input value={reason} onChange={e=>setReason(e.target.value)} placeholder="Explain why this request is rejected"/></label><Button className="w-full" variant="destructive" disabled={reject.isPending||reason.trim().length<3} onClick={()=>reject.mutate({id:selected.id,reason:reason.trim()})}>{reject.isPending?"Rejecting…":"Reject & return funds"}</Button></>}
     {selected.status==="approved"&&<><label className="block text-sm font-medium">Successful bank UTR / transaction reference<Input value={reference} onChange={e=>setReference(e.target.value)} placeholder="Enter bank-confirmed reference"/></label><Button className="w-full" disabled={markPaid.isPending||reference.trim().length<3} onClick={()=>markPaid.mutate(selected.id)}>{markPaid.isPending?"Recording…":"Confirm & Mark as Paid"}</Button><p className="text-xs text-muted-foreground">Make the real bank transfer first. This action records the successful transfer; it does not initiate a bank payment.</p></>}
     {["completed","processing","rejected","failed","cancelled","reservation_processing","reservation_reconciliation","payout_initiating","payout_unknown","payout_failure_processing","payout_reversal_review","rejection_processing"].includes(selected.status)&&<div className="rounded-md border p-3 text-sm"><p>Payment / request status: <strong>{statusLabel(selected.status)}</strong></p>{selected.manualBankReference&&<p className="mt-1">Bank reference: {selected.manualBankReference}</p>}{selected.rejectionReason&&<p className="mt-1">Reason: {selected.rejectionReason}</p>}{selected.payoutError&&<p className="mt-1 text-amber-700">Payout issue: {selected.payoutError}</p>}{selected.reconciliationRequiredAt&&<p className="mt-1 text-amber-700">Admin reconciliation is required before another money action.</p>}{selected.paidAt&&<p className="mt-1">Paid: {new Date(selected.paidAt).toLocaleString("en-IN")}</p>}</div>}
    </>}
   </CardContent></Card>
  </div>
  <Card><CardHeader><CardTitle>Farmer withdrawal history</CardTitle></CardHeader><CardContent><div className="overflow-x-auto"><table className="w-full min-w-[600px] text-sm"><thead><tr className="border-b text-left text-muted-foreground"><th className="p-2">Farmer</th><th className="p-2">Amount</th><th className="p-2">Status</th><th className="p-2">Bank reference</th><th className="p-2">Updated</th></tr></thead><tbody>{rows.map((w:any)=><tr key={w.id} className="border-b"><td className="p-2">{w.user?.name||"Farmer"}</td><td className="p-2">{money(w.amount)}</td><td className="p-2"><Badge variant={badgeVariant(w.status)}>{statusLabel(w.status)}</Badge></td><td className="p-2">{w.manualBankReference||"—"}</td><td className="p-2">{w.updatedAt||w.paidAt?new Date(w.updatedAt||w.paidAt).toLocaleString("en-IN"):"—"}</td></tr>)}</tbody></table></div></CardContent></Card>
 </div>;
}
