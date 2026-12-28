"use client";

import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../../lib/api/client";
import { Card, CardContent, CardHeader, CardTitle } from "../../../components/ui/card";
import { Button } from "../../../components/ui/button";
import { Input } from "../../../components/ui/input";
import { Badge } from "../../../components/ui/badge";
import toast from "react-hot-toast";

const money = (value: number) => "₹" + Number(value || 0).toLocaleString("en-IN");
const payloadOf = (value: any) => value?.data?.data ?? value?.data ?? value ?? {};

export default function LocalHubFinancePage() {
  const [selectedHubId, setSelectedHubId] = useState("all");
  const [selectedRequestId, setSelectedRequestId] = useState("");
  const [partialPartnerIds, setPartialPartnerIds] = useState("");
  const [decisionNotes, setDecisionNotes] = useState("");
  const [search, setSearch] = useState("");
  const qc = useQueryClient();
  const financeQuery = useQuery({
    queryKey: ["warehouseLocalHubFinance"],
    queryFn: async () => payloadOf(await api.get("/warehouse/me/local-hub-finance")),
    refetchInterval: 20000,
    retry: 1,
  });
  const decision = useMutation({
    mutationFn: (input: { requestId: string; action: "approve" | "partial" | "reject"; approvedPartnerIds?: string[]; notes?: string }) =>
      api.post("/warehouse/me/local-hub-finance/requests/" + input.requestId + "/decision", {
        action: input.action,
        approvedPartnerIds: input.approvedPartnerIds || [],
        notes: input.notes || undefined,
      }),
    onSuccess: (response: any) => {
      toast.success(payloadOf(response).message || "Funding request updated");
      setDecisionNotes("");
      setPartialPartnerIds("");
      setSelectedRequestId("");
      qc.invalidateQueries({ queryKey: ["warehouseLocalHubFinance"] });
    },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not update funding request"),
  });
  const data = financeQuery.data || {};
  const hubs: any[] = data.hubs || [];
  const requests: any[] = data.requests || [];
  const visibleRequests = requests.filter((row) =>
    (selectedHubId === "all" || row.hubId === selectedHubId) &&
    [row.hubName, row.district, row.workDate, row.status].join(" ").toLowerCase().includes(search.toLowerCase())
  );
  const selected = visibleRequests.find((row) => row.id === selectedRequestId) || visibleRequests[0] || null;
  const selectedHub = (data.hubFinance || []).find((hub: any) => hub.id === selectedHubId) || (data.hubFinance || [])[0] || null;
  const [financeTab, setFinanceTab] = useState<"requests" | "payments" | "ledger">("requests");
  const payments: any[] = data.payments || [];
  const ledger: any[] = data.ledger || [];
  const pending = requests.filter((row) => ["submitted", "under_review"].includes(row.status));
  const requestedTotal = requests.reduce((sum, row) => sum + Number(row.requestedAmount || 0), 0);
  const approvedTotal = requests.reduce((sum, row) => sum + Number(row.approvedAmount || 0), 0);
  const hubTotals = useMemo(() => hubs.map((hub) => {
    const finance = (data.hubFinance || []).find((row: any) => row.id === hub.id) || {};
    return {
      ...hub,
      requested: Number(finance.requestedAmount || 0),
      approved: Number(finance.approvedAmount || 0),
      allocated: Number(finance.allocatedAmount || 0),
      paid: Number(finance.paidAmount || 0),
      available: Number(finance.availableAmount || 0),
      pending: Number(finance.pendingAmount || 0),
      managerName: finance.managerName || "",
    };
  }), [hubs, data.hubFinance]);
  const runDecision = (action: "approve" | "partial" | "reject") => {
    if (!selected) return;
    const ids = partialPartnerIds.split(/[,;\s]+/).map((value) => value.trim()).filter(Boolean);
    if (action === "partial" && (!ids.length || ids.some((id) => !(selected.partnerIds || []).includes(id)))) {
      toast.error("Enter valid partner IDs included in this request.");
      return;
    }
    if (action === "reject" && !decisionNotes.trim()) {
      toast.error("Enter a reason before rejecting this request.");
      return;
    }
    decision.mutate({ requestId: selected.id, action, approvedPartnerIds: action === "partial" ? ids : [], notes: decisionNotes.trim() });
  };

  if (financeQuery.isLoading) return <div className="p-8 text-center text-sm text-muted-foreground">Loading Local Hub financial overview…</div>;
  if (financeQuery.isError) return <Card><CardContent className="p-8 text-center text-sm text-rose-700">Could not load Local Hub finance. Refresh and try again.</CardContent></Card>;

  return <div className="space-y-5">
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div><p className="text-sm font-semibold text-emerald-700">Finance & Reporting</p><h1 className="text-2xl font-bold tracking-tight">Local Hub Finance</h1><p className="mt-1 text-sm text-muted-foreground">Manage funding requests and partner-payment allocations for Local Hubs created under {data.warehouse?.name || "your warehouse"}.</p></div>
      <Button variant="outline" onClick={() => financeQuery.refetch()} disabled={financeQuery.isFetching}>Refresh</Button>
    </div>
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-6">
      {[
        ["Total Local Hubs", hubs.length],
        ["Funding Requests", requests.length],
        ["Awaiting Review", pending.length],
        ["Total Requested", money(requestedTotal)],
        ["Approved / Allocated", money(data.allocatedAmount || approvedTotal)],
        ["Partner Payments Used", money(data.paidAmount || 0)],
      ].map(([label, value]: any) => <Card key={label}><CardContent className="p-4"><p className="text-xs text-muted-foreground">{label}</p><p className="mt-1 text-xl font-bold tabular-nums">{value}</p></CardContent></Card>)}
    </div>
    <Card>
      <CardHeader><CardTitle className="text-base">Local Hub Financial Overview</CardTitle></CardHeader>
      <CardContent className="overflow-x-auto p-0">
        <table className="w-full min-w-[700px] text-sm">
          <thead className="bg-muted/50 text-left text-xs text-muted-foreground"><tr><th className="p-3">Local Hub</th><th className="p-3">District</th><th className="p-3 text-right">Requested</th><th className="p-3 text-right">Approved</th><th className="p-3 text-right">Paid to Partners</th><th className="p-3 text-right">Available</th><th className="p-3 text-right">Awaiting Review</th><th className="p-3">Action</th></tr></thead>
          <tbody>{hubTotals.map((hub: any) => <tr key={hub.id} className={"border-t " + (selectedHubId === hub.id ? "bg-emerald-50" : "")}>
            <td className="p-3 font-semibold">{hub.name}</td><td className="p-3">{hub.district || "—"}</td><td className="p-3 text-right">{money(hub.requested)}</td><td className="p-3 text-right">{money(hub.approved)}</td><td className="p-3 text-right">{money(hub.paid)}</td><td className="p-3 text-right">{money(hub.available)}</td><td className="p-3 text-right">{money(hub.pending)}</td><td className="p-3"><Button size="sm" variant="outline" onClick={() => setSelectedHubId(selectedHubId === hub.id ? "all" : hub.id)}>{selectedHubId === hub.id ? "Show All" : "View Requests"}</Button></td>
          </tr>)}</tbody>
        </table>
        {!hubs.length && <p className="p-8 text-center text-sm text-muted-foreground">No Local Hubs are currently registered under this warehouse.</p>}
      </CardContent>
    </Card>
    {selectedHub && <Card className="border-emerald-200"><CardContent className="grid gap-3 p-4 sm:grid-cols-2 xl:grid-cols-6"><div className="xl:col-span-2"><p className="text-xs text-muted-foreground">Selected Local Hub</p><p className="font-semibold">{selectedHub.name}</p><p className="text-xs text-muted-foreground">{selectedHub.district || "District unavailable"}{selectedHub.managerName ? " · "+selectedHub.managerName : ""}</p></div><div><p className="text-xs text-muted-foreground">Requested</p><p className="font-semibold">{money(selectedHub.requested)}</p></div><div><p className="text-xs text-muted-foreground">Allocated</p><p className="font-semibold">{money(selectedHub.allocated)}</p></div><div><p className="text-xs text-muted-foreground">Paid to Partners</p><p className="font-semibold">{money(selectedHub.paid)}</p></div><div><p className="text-xs text-muted-foreground">Available Balance</p><p className="font-semibold text-emerald-700">{money(selectedHub.available)}</p></div></CardContent></Card>}
    <div className="flex flex-wrap gap-2">
      <Button size="sm" variant={financeTab === "requests" ? "default" : "outline"} onClick={() => setFinanceTab("requests")}>Funding Requests ({requests.length})</Button>
      <Button size="sm" variant={financeTab === "payments" ? "default" : "outline"} onClick={() => setFinanceTab("payments")}>Partner Payment History ({payments.length})</Button>
      <Button size="sm" variant={financeTab === "ledger" ? "default" : "outline"} onClick={() => setFinanceTab("ledger")}>Financial Ledger ({ledger.length})</Button>
    </div>
    {financeTab === "payments" ? <Card><CardHeader><CardTitle className="text-base">Local Hub Partner Payment History</CardTitle></CardHeader><CardContent className="overflow-x-auto p-0"><table className="w-full min-w-[850px] text-sm"><thead className="bg-muted/50 text-left text-xs text-muted-foreground"><tr><th className="p-3">Paid At</th><th className="p-3">Local Hub</th><th className="p-3">Partner</th><th className="p-3">Work Date</th><th className="p-3 text-right">Amount</th><th className="p-3">Method</th><th className="p-3">Reference</th></tr></thead><tbody>{payments.filter(row => selectedHubId === "all" || row.hubId === selectedHubId).map(row => <tr key={row.settlementId} className="border-t"><td className="p-3 whitespace-nowrap">{row.paidAt ? new Date(row.paidAt).toLocaleString("en-IN") : "—"}</td><td className="p-3">{row.hubName}</td><td className="p-3">{row.partnerName}<p className="text-xs text-muted-foreground">{row.partnerCode}</p></td><td className="p-3">{row.workDate}</td><td className="p-3 text-right font-semibold">{money(row.amount)}</td><td className="p-3">{String(row.paymentMethod || "").replaceAll("_", " ")}</td><td className="p-3">{row.reference || "—"}</td></tr>)}</tbody></table>{!payments.length && <p className="p-8 text-center text-sm text-muted-foreground">No partner payments recorded yet.</p>}</CardContent></Card> : financeTab === "ledger" ? <Card><CardHeader><CardTitle className="text-base">Local Hub Financial Ledger</CardTitle></CardHeader><CardContent className="overflow-x-auto p-0"><table className="w-full min-w-[700px] text-sm"><thead className="bg-muted/50 text-left text-xs text-muted-foreground"><tr><th className="p-3">Date</th><th className="p-3">Local Hub</th><th className="p-3">Transaction</th><th className="p-3">Work Date</th><th className="p-3 text-right">Amount</th></tr></thead><tbody>{ledger.filter(row => selectedHubId === "all" || row.hubId === selectedHubId).map(row => <tr key={row.id} className="border-t"><td className="p-3">{row.createdAt ? new Date(row.createdAt).toLocaleString("en-IN") : "—"}</td><td className="p-3">{hubs.find((hub:any)=>hub.id===row.hubId)?.name || "Local Hub"}</td><td className="p-3">{String(row.type).replaceAll("_", " ")}</td><td className="p-3">{row.workDate || "—"}</td><td className={"p-3 text-right font-semibold " + (row.amount < 0 ? "text-rose-700" : "text-emerald-700")}>{money(row.amount)}</td></tr>)}</tbody></table>{!ledger.length && <p className="p-8 text-center text-sm text-muted-foreground">No financial ledger entries yet.</p>}</CardContent></Card> : <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1fr)_440px]">
      <Card className="min-w-0 overflow-hidden">
        <CardHeader className="space-y-3"><CardTitle className="text-base">Local Hub Funding Requests</CardTitle><div className="flex flex-wrap gap-2"><Input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search hub, district, date or status…" className="min-w-[220px] flex-1"/><Button variant={selectedHubId === "all" ? "default" : "outline"} onClick={() => setSelectedHubId("all")}>All Hubs</Button></div></CardHeader>
        <CardContent className="overflow-x-auto p-0">
          <table className="w-full min-w-[760px] text-sm"><thead className="bg-muted/50 text-left text-xs text-muted-foreground"><tr><th className="p-3">Local Hub</th><th className="p-3">Work Date</th><th className="p-3 text-right">Partners</th><th className="p-3 text-right">Requested</th><th className="p-3 text-right">Approved</th><th className="p-3">Status</th></tr></thead>
            <tbody>{visibleRequests.map((row: any) => <tr key={row.id} onClick={() => setSelectedRequestId(row.id)} className={"cursor-pointer border-t hover:bg-muted/40 " + (selected?.id === row.id ? "bg-emerald-50" : "")}>
              <td className="p-3 font-semibold">{row.hubName}<p className="text-xs font-normal text-muted-foreground">{row.district}</p></td><td className="p-3 whitespace-nowrap">{row.workDate}</td><td className="p-3 text-right">{(row.partnerIds || []).length}</td><td className="p-3 text-right font-semibold">{money(row.requestedAmount)}</td><td className="p-3 text-right">{money(row.approvedAmount)}</td><td className="p-3"><Badge variant={row.status === "approved" ? "success" : row.status === "rejected" ? "destructive" : "warning"}>{String(row.status || "").replaceAll("_", " ")}</Badge></td>
            </tr>)}</tbody>
          </table>
          {!visibleRequests.length && <p className="p-8 text-center text-sm text-muted-foreground">No funding requests match this filter.</p>}
        </CardContent>
      </Card>
      <Card className="min-h-[560px] overflow-hidden border-emerald-200">
        <CardHeader className="border-b bg-emerald-50/70"><CardTitle className="text-base">Funding Request Review</CardTitle><p className="text-sm text-muted-foreground">Approve, partially approve or reject the selected Local Hub request.</p></CardHeader>
        <CardContent className="space-y-4 p-5">
          {!selected ? <p className="rounded-lg border border-dashed p-8 text-center text-sm text-muted-foreground">Select a funding request to review.</p> : <>
            <div><p className="text-lg font-bold">{selected.hubName}</p><p className="text-xs text-muted-foreground">{selected.district} · {selected.workDate}</p></div>
            <div className="rounded-lg bg-muted/40 p-4 text-sm space-y-2">
              <div className="flex justify-between"><span className="text-muted-foreground">Requested partner count</span><strong>{(selected.partnerIds || []).length}</strong></div>
              <div className="flex justify-between"><span className="text-muted-foreground">Requested amount</span><strong>{money(selected.requestedAmount)}</strong></div>
              <div className="flex justify-between"><span className="text-muted-foreground">Approved amount</span><strong>{money(selected.approvedAmount)}</strong></div>
              <div className="flex justify-between"><span className="text-muted-foreground">Request status</span><strong>{String(selected.status).replaceAll("_", " ")}</strong></div>
            </div>
            <div className="rounded-lg border p-3 space-y-1">
              <div className="flex items-center justify-between gap-2"><p className="text-sm font-semibold">Local Hub beneficiary bank account</p><Badge variant={selected.bankAccount?.verificationStatus === "confirmed" ? "success" : "warning"}>{selected.bankAccount?.verificationStatus === "confirmed" ? "Confirmed by hub" : "Not confirmed"}</Badge></div>
              {selected.bankAccount?.accountNumber ? <>
                <p className="text-sm font-medium">{selected.bankAccount.accountHolderName}</p>
                <p className="text-sm text-muted-foreground">{selected.bankAccount.bankName} · Account •••• {String(selected.bankAccount.accountNumber).slice(-4)}</p>
                <p className="text-xs text-muted-foreground">IFSC: {selected.bankAccount.ifscCode}</p>
                <p className="text-xs text-muted-foreground">Beneficiary details are a snapshot captured when the request was submitted. Verify independently before any external bank transfer.</p>
              </> : <p className="text-sm text-amber-700">This request has no bank-account snapshot. Ask the Local Hub to save and confirm its beneficiary account, then submit a new request.</p>}
            </div>
            {selected.notes && <p className="text-sm text-muted-foreground">Hub note: {selected.notes}</p>}
            {selected.decisionNotes && <p className="rounded-md bg-muted p-3 text-sm">Previous decision: {selected.decisionNotes}</p>}
            {["submitted", "under_review"].includes(selected.status) ? <>
              <div className="space-y-1"><label className="text-sm font-medium">Partial approval — partner IDs (optional)</label><textarea className="min-h-20 w-full rounded-md border bg-background p-2 text-sm" value={partialPartnerIds} onChange={(event) => setPartialPartnerIds(event.target.value)} placeholder={(selected.partnerIds || []).join(", ")}/><p className="text-xs text-muted-foreground">Enter the exact partner IDs to approve. Leave blank and choose Approve Full Request to approve everyone.</p></div>
              <div className="space-y-1"><label className="text-sm font-medium">Decision notes / rejection reason</label><textarea className="min-h-20 w-full rounded-md border bg-background p-2 text-sm" value={decisionNotes} onChange={(event) => setDecisionNotes(event.target.value)} placeholder="Add approval notes or explain rejection…"/></div>
              <Button className="w-full bg-emerald-700 hover:bg-emerald-800" disabled={decision.isPending} onClick={() => runDecision("approve")}>Approve Full Request · {money(selected.requestedAmount)}</Button>
              <Button variant="outline" className="w-full" disabled={decision.isPending || !partialPartnerIds.trim()} onClick={() => runDecision("partial")}>Approve Selected Partners</Button>
              <Button variant="destructive" className="w-full" disabled={decision.isPending || !decisionNotes.trim()} onClick={() => runDecision("reject")}>Reject Request</Button>
            </> : <p className="rounded-lg border p-3 text-sm text-muted-foreground">This request has already been decided. Its approval record is retained in the financial history.</p>}
          </>}
        </CardContent>
      </Card>
    </div>}
    <p className="text-xs text-muted-foreground">Warehouse approval creates a hub-specific allocation record. It does not itself transfer bank funds. Actual payment execution and bank reconciliation must be recorded separately.</p>
  </div>;
}
