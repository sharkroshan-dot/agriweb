"use client";

import { useState } from "react";
import Link from "next/link";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import {
  Wallet,
  TrendingUp,
  Clock,
  Landmark,
  ArrowDownToLine,
  X,
  Loader2,
  IndianRupee,
  ArrowUpRight,
  Search,
  Download,
  Eye,
  Truck,
} from "lucide-react";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "../../../components/ui/card";
import { Button } from "../../../components/ui/button";
import { Input } from "../../../components/ui/input";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "../../../components/ui/dialog";
import { Badge } from "../../../components/ui/badge";
import { cn, formatPrice, formatDate } from "../../../lib/utils";
import { api } from "../../../lib/api/client";
import { FarmerPageHeader } from "../../../components/farmer/farmer-page-header";

const SUMMARY_CARDS = [
  {
    key: "totalEarnings",
    label: "Total Earnings",
    icon: TrendingUp,
    color: "text-emerald-600",
    format: (v: any) => formatPrice(v ?? 0),
  },
  {
    key: "availableBalance",
    label: "Available Balance",
    icon: Wallet,
    color: "text-blue-600",
    format: (v: any) => formatPrice(v ?? 0),
  },
  {
    key: "pendingEarnings",
    label: "Pending Earnings",
    icon: Clock,
    color: "text-amber-600",
    format: (v: any) => formatPrice(v ?? 0),
  },
  {
    key: "totalWithdrawn",
    label: "Total Withdrawn",
    icon: Landmark,
    color: "text-purple-600",
    format: (v: any) => formatPrice(v ?? 0),
  },
];

const PERIOD_CARDS = [
  { key: "todayEarnings", label: "Today" },
  { key: "weekEarnings", label: "This Week" },
  { key: "monthEarnings", label: "This Month" },
];

const PickupCommissionBanner = ({ amount }: { amount: number }) => {
  if (!amount || amount <= 0) return null;
  return (
    <Card className="border-amber-200 bg-amber-50/60">
      <CardContent className="flex items-start gap-3 p-4">
        <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-amber-100 text-amber-700">
          <Clock className="h-5 w-5" />
        </div>
        <div className="text-sm">
          <p className="font-semibold text-amber-800">
            Outstanding farm-pickup commission: {formatPrice(amount)}
          </p>
          <p className="mt-0.5 text-amber-700">
            This is the platform commission owed on Cash-on-Pickup orders where you collected
            the payment in cash. It will be deducted automatically from your next online sale
            settlement — no separate payment needed.
          </p>
        </div>
      </CardContent>
    </Card>
  );
};

export default function FarmerEarningsPage() {
  const [withdrawOpen, setWithdrawOpen] = useState(false);
  const [amount, setAmount] = useState("");
  const [accountHolder, setAccountHolder] = useState("");
  const [accountNumber, setAccountNumber] = useState("");
  const [ifsc, setIfsc] = useState("");
  const [bankName, setBankName] = useState("");
  const [useDifferentBank, setUseDifferentBank] = useState(false);
  const [confirmAccountNumber, setConfirmAccountNumber] = useState("");
  const [settlementFilter, setSettlementFilter] = useState("all");
  const [settlementSearch, setSettlementSearch] = useState("");
  const [selectedSettlement, setSelectedSettlement] = useState<any>(null);
  const [activeTab, setActiveTab] = useState("settlements");
  const queryClient = useQueryClient();

  const { data, isLoading } = useQuery({
    queryKey: ["farmerEarnings"],
    queryFn: () => api.get("/farmers/me/earnings"),
  });

  const { data: settingsData } = useQuery({ queryKey: ["farmerSettings"], queryFn: () => api.get("/settings/mine") });
  const { data: dashboardData } = useQuery({ queryKey: ["farmerEarningsTrend"], queryFn: () => api.get("/farmers/me/dashboard?period=month") });

  const { data: settlementData } = useQuery({
    queryKey: ["farmerSettlements"],
    queryFn: () => api.get("/settlements/me"),
  });

  const withdraw = useMutation({
    mutationFn: (body: any) => api.post("/payments/wallet/withdraw", body),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["farmerEarnings"] });
      setWithdrawOpen(false);
      setAmount("");
    },
  });

  const earnings = (data as any)?.data ?? {};
  const transactions = earnings.recentTransactions ?? [];
  const withdrawals = earnings.withdrawals ?? [];
  const settlements = (settlementData as any)?.data ?? [];
  const available = Number(earnings.availableBalance ?? 0);
  const payoutSettings = (settingsData as any)?.data?.payouts ?? {};
  const bankAccountDisplay = payoutSettings.accountNumber ? `•••• ${String(payoutSettings.accountNumber).slice(-4)}` : "Bank account not added";
  const currentSettlement = selectedSettlement || settlements[0] || null;
  const revenueTrend = (dashboardData as any)?.revenueTrend ?? (dashboardData as any)?.data?.revenueTrend ?? [];
  const trendMax = Math.max(1, ...revenueTrend.map((point: any) => Number(point.revenue || 0)));
  const savedBankAccount = {
    accountHolder: payoutSettings.accountHolder || payoutSettings.name || "",
    accountNumber: payoutSettings.accountNumber || (typeof payoutSettings.bankAccount === "object" ? payoutSettings.bankAccount.accountNumber : ""),
    ifsc: payoutSettings.ifsc || (typeof payoutSettings.bankAccount === "object" ? payoutSettings.bankAccount.ifsc : ""),
    bankName: payoutSettings.bankName || (typeof payoutSettings.bankAccount === "object" ? payoutSettings.bankAccount.bankName : ""),
    upiId: payoutSettings.upiId || "",
  };
  const payoutBankConfigured = Boolean(savedBankAccount.upiId || (savedBankAccount.accountNumber && savedBankAccount.ifsc && savedBankAccount.accountHolder));
  const activeBankAccount = payoutBankConfigured && !useDifferentBank ? savedBankAccount : { accountHolder, accountNumber, ifsc, bankName };
  const savedAccountConfirmed = Boolean(savedBankAccount.accountNumber) && confirmAccountNumber.trim() === String(savedBankAccount.accountNumber).trim();
  const withdrawAmount = Number(amount || 0);
  const filteredSettlements = settlements.filter((s: any) => {
    const status = String(s.status || "pending").toLowerCase();
    const q = settlementSearch.trim().toLowerCase();
    return (settlementFilter === "all" || status === settlementFilter) && (!q || [s.id, s.settlementId, s.orderId].some((v) => String(v ?? "").toLowerCase().includes(q)));
  });

  const withdrawalBadgeVariant = (status: string): "success" | "warning" | "destructive" | "secondary" => {
    switch (status) {
      case "completed":
      case "processed":
        return "success";
      case "processing":
      case "pending":
      case "queued":
        return "warning";
      case "failed":
      case "cancelled":
      case "reversed":
        return "destructive";
      default:
        return "secondary";
    }
  };

  const withdrawalMethod = (bankAccount: any) =>
    bankAccount?.upiId ? "UPI" : "Bank transfer";

  if (isLoading) {
    return (
      <div className="space-y-4">
        <div className="h-12 w-48 animate-pulse rounded bg-gray-200" />
        <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-4">
          {[0, 1, 2, 3].map((i) => (
            <div key={i} className="h-32 animate-pulse rounded-xl bg-gray-200" />
          ))}
        </div>
      </div>
    );
  }

  const canWithdraw = withdrawAmount >= 100 && withdrawAmount <= available;

  return (
    <div className="space-y-6">
      <FarmerPageHeader title="Earnings & payouts" description="Track order settlements, pending payments, wallet balance and completed payouts.">
        <Button
          onClick={() => setWithdrawOpen(true)}
          disabled={available <= 0}
          title={available <= 0 ? "No balance available to withdraw" : undefined}
        >
          <ArrowDownToLine className="mr-2 h-4 w-4" />
          Withdraw to Bank
        </Button>
      </FarmerPageHeader>

      <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-4">
        {SUMMARY_CARDS.map(({ key, label, icon: Icon, color, format }) => (
          <Card key={key}>
            <CardContent className="p-6">
              <div className="flex items-center justify-between">
                <div className="space-y-1">
                  <p className="text-sm text-gray-500">{label}</p>
                  <p className="text-2xl font-bold">{format(earnings[key])}</p>
                </div>
                <div className={cn("rounded-full bg-gray-100 p-2", color)}>
                  <Icon className="h-5 w-5" />
                </div>
              </div>
            </CardContent>
          </Card>
        ))}
      </div>



      <div className="grid gap-4 md:grid-cols-3">
        {PERIOD_CARDS.map(({ key, label }) => (
          <Card key={key} className="rounded-xl border-slate-200 shadow-sm"><CardContent className="flex items-center justify-between p-4"><div><p className="text-xs font-medium text-slate-500">{label}</p><p className="mt-1 text-xl font-bold text-slate-900">{formatPrice(earnings[key] ?? 0)}</p></div><IndianRupee className="h-5 w-5 text-emerald-600" /></CardContent></Card>
        ))}
      </div>

      <Card className="rounded-xl border-slate-200 shadow-sm">
        <CardHeader className="pb-2"><div className="flex flex-wrap items-center justify-between gap-2"><div><CardTitle className="text-base">30-day sales trend</CardTitle><CardDescription>Daily order revenue recorded for your farm. This is sales revenue, not your net payout.</CardDescription></div><Badge variant="secondary">Last 30 days</Badge></div></CardHeader>
        <CardContent>
          {revenueTrend.length ? <div className="flex h-44 items-end gap-1 overflow-x-auto border-b border-slate-100 pb-2">{revenueTrend.map((point:any,index:number)=><div key={point.name || index} className="group flex min-w-[12px] flex-1 flex-col items-center justify-end gap-1"><div title={`${point.name}: ${formatPrice(point.revenue || 0)} · ${point.orders || 0} orders`} className="w-full max-w-5 rounded-t bg-emerald-500 transition hover:bg-emerald-700" style={{height:`${Math.max(3,(Number(point.revenue||0)/trendMax)*128)}px`}}/><span className="text-[9px] text-slate-400">{index%5===0?point.name:""}</span></div>)}</div> : <div className="flex h-32 items-center justify-center rounded-lg bg-slate-50 text-sm text-slate-500">No dated sales trend is available yet.</div>}
          <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-500"><span>Based on order dates and recorded order totals.</span><span>{revenueTrend.reduce((sum:number,p:any)=>sum+Number(p.orders||0),0)} orders in period</span></div>
        </CardContent>
      </Card>

      <div className="grid items-start gap-5 2xl:grid-cols-[minmax(0,1.7fr)_minmax(340px,0.9fr)]">
        <div className="min-w-0 space-y-5">
          <Card className="overflow-hidden rounded-xl border-slate-200 shadow-sm">
            <CardHeader className="border-b border-slate-100 pb-3"><div className="flex flex-wrap items-center justify-between gap-3"><div><CardTitle className="text-lg">Settlement Records</CardTitle><CardDescription>Review order-wise earnings, deductions and payout status.</CardDescription></div><Button type="button" size="sm" variant="outline" onClick={() => { const rows = [["Settlement ID","Order ID","Date","Net Amount","Status"], ...filteredSettlements.map((s:any) => [s.settlementId || s.id || "",s.orderId || "",s.createdAt || "",s.amount ?? s.netAmount ?? 0,s.status || "pending"])]; const csv = rows.map((row) => row.map((v) => '"' + String(v).replace(/"/g, '""') + '"' ).join(",")).join("\n"); const url = URL.createObjectURL(new Blob([csv],{type:"text/csv;charset=utf-8"})); const a = document.createElement("a"); a.href=url; a.download="farmer-settlements.csv"; a.click(); URL.revokeObjectURL(url); }} disabled={!filteredSettlements.length}><Download className="mr-2 h-4 w-4" />Export statement</Button></div></CardHeader>
            <CardContent className="space-y-4 p-4">
              <div className="flex flex-wrap gap-2 border-b pb-3">
                {[["settlements","Settlement Records"],["transactions","Transaction History"],["collection","Collection Details"],["withdrawals","Withdrawal History"]].map(([key,label]) => <button key={key} type="button" onClick={() => setActiveTab(key)} className={cn("rounded-lg px-3 py-2 text-xs font-semibold transition",activeTab===key?"bg-emerald-700 text-white":"bg-slate-100 text-slate-700 hover:bg-emerald-50")}>{label}</button>)}
              </div>
              {activeTab === "settlements" && <><div className="grid gap-3 md:grid-cols-[minmax(0,1fr)_170px]"><div className="relative"><Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" /><Input value={settlementSearch} onChange={(e)=>setSettlementSearch(e.target.value)} placeholder="Search settlement or order ID" className="pl-9" /></div><select value={settlementFilter} onChange={(e)=>setSettlementFilter(e.target.value)} className="h-10 rounded-md border border-slate-200 bg-white px-3 text-sm"><option value="all">All statuses</option><option value="pending">Pending</option><option value="approved">Approved</option><option value="processing">Processing</option><option value="paid">Paid</option><option value="completed">Completed</option><option value="failed">Failed</option></select></div>
                <div className="overflow-x-auto"><table className="w-full min-w-[720px] text-left text-sm"><thead className="bg-slate-50 text-xs text-slate-600"><tr>{["Settlement ID","Order ID","Product value","Commission","Collection cost","Net amount","Status",""].map(h=><th key={h} className="px-3 py-3 font-semibold">{h}</th>)}</tr></thead><tbody className="divide-y divide-slate-100">{filteredSettlements.map((s:any,i:number)=><tr key={s.id||s.settlementId||i} className={cn("hover:bg-emerald-50/50",currentSettlement===s&&"bg-emerald-50")}><td className="px-3 py-3 font-semibold text-emerald-800">{s.settlementId||s.id||"—"}</td><td className="px-3 py-3">{s.orderId||"—"}</td><td className="px-3 py-3">{s.grossAmount??s.productValue??s.originalProductValue==null?"—":formatPrice(s.grossAmount??s.productValue??s.originalProductValue)}</td><td className="px-3 py-3">{s.commissionAmount??s.platformCommission==null?"—":formatPrice(s.commissionAmount??s.platformCommission)}</td><td className="px-3 py-3">{s.collectionCostShare??s.farmCollectionCost==null?"—":formatPrice(s.collectionCostShare??s.farmCollectionCost)}</td><td className="px-3 py-3 font-bold">{formatPrice(s.amount??s.netAmount??0)}</td><td className="px-3 py-3"><Badge variant={["paid","completed"].includes(String(s.status).toLowerCase())?"success":s.status==="failed"?"destructive":"warning"} className="capitalize">{s.status||"pending"}</Badge></td><td className="px-3 py-3"><Button size="sm" variant="ghost" onClick={()=>setSelectedSettlement(s)}><Eye className="mr-1 h-4 w-4"/>View</Button></td></tr>)}</tbody></table></div><p className="text-xs text-slate-500">Showing {filteredSettlements.length} matching settlement records.</p></>}
              {activeTab === "transactions" && <div className="divide-y">{transactions.length?transactions.map((t:any,i:number)=><div key={t.id||i} className="flex items-center justify-between gap-3 py-3"><div><p className="text-sm font-medium">{t.description||(t.type==="credit"?"Earnings":"Withdrawal")}</p><p className="text-xs text-slate-500">{formatDate(t.createdAt)}</p></div><strong className={t.type==="credit"?"text-emerald-700":"text-rose-600"}>{t.type==="credit"?"+":"−"}{formatPrice(t.amount??0)}</strong></div>):<p className="py-8 text-center text-sm text-slate-500">No transactions recorded.</p>}</div>}
              {activeTab === "collection" && <div className="space-y-3">{filteredSettlements.filter((s:any)=>s.tripId||s.collectionTripId||s.collectionCostShare||s.farmCollectionCost).map((s:any,i:number)=><div key={s.id||i} className="rounded-lg border p-3"><p className="font-semibold text-sm">Trip {s.tripId||s.collectionTripId||"Reference pending"}</p><p className="mt-1 text-xs text-slate-500">Order {s.orderId||"—"} · Farmer collection cost share</p><p className="mt-2 font-semibold">{formatPrice(s.collectionCostShare??s.farmCollectionCost??0)}</p></div>)}{!filteredSettlements.some((s:any)=>s.tripId||s.collectionTripId||s.collectionCostShare||s.farmCollectionCost)&&<p className="py-8 text-center text-sm text-slate-500">Collection trip and weight details are not yet supplied by the settlement API.</p>}</div>}
              {activeTab === "withdrawals" && <div className="divide-y">{withdrawals.length?withdrawals.map((w:any,i:number)=><div key={w.id||i} className="flex items-center justify-between py-3"><div><p className="font-semibold">{formatPrice(w.amount??0)}</p><p className="text-xs text-slate-500">{withdrawalMethod(w.bankAccount)} · {formatDate(w.createdAt)}{w.simulated?" · Simulated payout":""}</p></div><Badge variant={withdrawalBadgeVariant(w.status)} className="capitalize">{w.status}</Badge></div>):<p className="py-8 text-center text-sm text-slate-500">No withdrawals recorded.</p>}</div>}
            </CardContent>
          </Card>
        </div>

        <aside className="min-w-0 space-y-5">
          <Card className="rounded-xl border-slate-200 shadow-sm"><CardHeader className="pb-3"><div className="flex items-center justify-between gap-2"><CardTitle className="text-base">Settlement Details</CardTitle>{currentSettlement&&<Badge variant={["paid","completed"].includes(String(currentSettlement.status).toLowerCase())?"success":"warning"} className="capitalize">{currentSettlement.status||"pending"}</Badge>}</div><CardDescription>{currentSettlement?.settlementId||currentSettlement?.id||"Select a settlement"} · Order {currentSettlement?.orderId||"—"}</CardDescription></CardHeader><CardContent className="space-y-3 text-sm">{currentSettlement?<><div className="flex justify-between gap-3"><span className="text-slate-500">Original product value</span><strong>{currentSettlement.grossAmount??currentSettlement.productValue??currentSettlement.originalProductValue==null?"Not supplied":formatPrice(currentSettlement.grossAmount??currentSettlement.productValue??currentSettlement.originalProductValue)}</strong></div><div className="flex justify-between gap-3"><span className="text-slate-500">AgriConnect commission (5%)</span><strong>{currentSettlement.commissionAmount??currentSettlement.platformCommission==null?"Not supplied":formatPrice(currentSettlement.commissionAmount??currentSettlement.platformCommission)}</strong></div><div className="flex justify-between gap-3"><span className="text-slate-500">Farm collection cost share</span><strong>{currentSettlement.collectionCostShare??currentSettlement.farmCollectionCost==null?"Not supplied":formatPrice(currentSettlement.collectionCostShare??currentSettlement.farmCollectionCost)}</strong></div><div className="rounded-lg bg-emerald-50 p-3"><p className="text-xs font-medium text-emerald-800">Net farmer settlement</p><p className="text-2xl font-bold text-emerald-800">{formatPrice(currentSettlement.amount??currentSettlement.netAmount??0)}</p></div><div className="border-t pt-3 text-xs text-slate-500">Collection trip: {currentSettlement.tripId||currentSettlement.collectionTripId||"Not linked by backend"}<br/>Payout reference: {currentSettlement.paymentId||currentSettlement.payoutId||"Not available"}</div></>:<p className="py-6 text-center text-slate-500">No settlement selected.</p>}</CardContent></Card>
          <Card className="rounded-xl border-slate-200 shadow-sm"><CardHeader className="pb-2"><CardTitle className="text-base">Settlement Progress</CardTitle><CardDescription>Current status of the selected settlement.</CardDescription></CardHeader><CardContent><div className="grid grid-cols-4 gap-1 text-center text-[11px]"><div><div className={cn("mx-auto mb-2 h-3 w-3 rounded-full",currentSettlement?"bg-emerald-600":"bg-slate-300")}/><strong>Record</strong><p className="text-slate-500">{currentSettlement?"Created":"Waiting"}</p></div><div><div className={cn("mx-auto mb-2 h-3 w-3 rounded-full",currentSettlement?.calculatedAt||currentSettlement?"bg-emerald-600":"bg-slate-300")}/><strong>Calculated</strong><p className="text-slate-500">{currentSettlement?.calculatedAt?"Recorded":currentSettlement?"Amount recorded":"Waiting"}</p></div><div><div className={cn("mx-auto mb-2 h-3 w-3 rounded-full",["approved","processing","paid","completed"].includes(String(currentSettlement?.status).toLowerCase())?"bg-emerald-600":"bg-amber-500")}/><strong>Approval</strong><p className="text-slate-500">{currentSettlement?.status||"Pending"}</p></div><div><div className={cn("mx-auto mb-2 h-3 w-3 rounded-full",["paid","completed"].includes(String(currentSettlement?.status).toLowerCase())?"bg-emerald-600":"bg-slate-300")}/><strong>Payment</strong><p className="text-slate-500">{["paid","completed"].includes(String(currentSettlement?.status).toLowerCase())?"Received":"Awaiting"}</p></div></div></CardContent></Card>
          <Card className="rounded-xl border-emerald-200 bg-emerald-50/40 shadow-sm"><CardHeader className="pb-2"><CardTitle className="text-base">Withdraw to Bank</CardTitle><CardDescription>Available balance: {formatPrice(available)} · Minimum ₹100</CardDescription></CardHeader><CardContent className="space-y-3"><Input type="number" min="100" max={available} value={amount} onChange={(e)=>setAmount(e.target.value)} placeholder="Enter withdrawal amount" /><Button className="w-full bg-emerald-700 hover:bg-emerald-800" disabled={!canWithdraw} onClick={()=>setWithdrawOpen(true)}><ArrowDownToLine className="mr-2 h-4 w-4"/>Request withdrawal</Button><p className="text-[11px] text-slate-500">Only approved available balance can be withdrawn. Bank payout is confirmed after provider response.</p></CardContent></Card>
          <Card className="rounded-xl border-slate-200 shadow-sm"><CardHeader className="pb-2"><div className="flex items-center justify-between"><CardTitle className="text-base">Payout Bank Details</CardTitle><Badge variant={payoutBankConfigured?"success":"warning"}>{payoutBankConfigured?"Details saved":"Action required"}</Badge></div><CardDescription>Destination used for your withdrawal request.</CardDescription></CardHeader><CardContent className="space-y-2 text-sm"><div className="flex justify-between gap-3"><span className="text-slate-500">Account holder</span><strong>{payoutSettings.accountHolder||"Not supplied"}</strong></div><div className="flex justify-between gap-3"><span className="text-slate-500">Account number</span><strong>{bankAccountDisplay}</strong></div><div className="flex justify-between gap-3"><span className="text-slate-500">IFSC</span><strong>{payoutSettings.ifsc||"Not supplied"}</strong></div><div className="flex justify-between gap-3"><span className="text-slate-500">Bank / UPI</span><strong>{payoutSettings.bankName||payoutSettings.bankAccount||payoutSettings.upiId||"Not supplied"}</strong></div><Link href="/farmer/settings" className="inline-flex w-full items-center justify-center rounded-lg border border-emerald-200 px-3 py-2 text-xs font-semibold text-emerald-800 hover:bg-emerald-50">{payoutBankConfigured?"Manage payout details":"Add payout bank details"}</Link><p className="text-[11px] text-slate-500">Account information is read from saved Farmer Settings. Saving details does not itself verify the bank account.</p></CardContent></Card>
        </aside>
      </div>

      <Dialog open={withdrawOpen} onOpenChange={setWithdrawOpen}>
        <DialogContent>
          <div className="flex items-center justify-between">
            <DialogHeader>
              <DialogTitle>Withdraw to Bank</DialogTitle>
              <DialogDescription>
                Available balance: <span className="font-semibold text-emerald-600">{formatPrice(available)}</span> (min ₹100)
              </DialogDescription>
            </DialogHeader>
            <button
              onClick={() => setWithdrawOpen(false)}
              className="rounded-full p-1 text-gray-400 hover:bg-gray-100 hover:text-gray-600"
              aria-label="Close"
            >
              <X className="h-5 w-5" />
            </button>
          </div>

          <div className="space-y-3">
            <div>
              <label className="mb-1 block text-xs font-medium text-gray-600">Amount (₹)</label>
              <Input type="number" min={100} max={available} value={amount} onChange={(e) => setAmount(e.target.value)} placeholder="Enter amount" />
              <p className="mt-1 text-xs text-gray-500">Minimum ₹100 · Maximum {formatPrice(available)}</p>
            </div>
            {payoutBankConfigured && !useDifferentBank ? (
              <div className="rounded-lg border border-emerald-200 bg-emerald-50/60 p-4">
                <div className="flex items-center justify-between gap-2"><p className="text-sm font-semibold text-emerald-900">Saved payout account</p><Badge variant="success">Selected</Badge></div>
                <p className="mt-2 text-sm font-medium">{savedBankAccount.accountHolder || "Saved UPI account"}</p>
                <p className="text-sm text-slate-600">{savedBankAccount.upiId || ("Bank account •••• " + String(savedBankAccount.accountNumber).slice(-4))}</p>
                {!savedBankAccount.upiId && <p className="text-xs text-slate-500">{savedBankAccount.bankName || "Bank"} · IFSC {savedBankAccount.ifsc}</p>}
                <div className="mt-3">
                  <label className="mb-1 block text-xs font-medium text-slate-700">Re-enter account number to confirm</label>
                  <Input type="password" inputMode="numeric" autoComplete="off" value={confirmAccountNumber} onChange={(e) => setConfirmAccountNumber(e.target.value)} placeholder="Enter your saved account number" />
                  {confirmAccountNumber && !savedAccountConfirmed && <p className="mt-1 text-xs text-rose-600">Account number does not match the saved bank account.</p>}
                  {savedAccountConfirmed && <p className="mt-1 text-xs text-emerald-700">Account number confirmed.</p>}
                </div>
                <p className="mt-2 text-xs text-slate-500">For security, re-enter the account number. The saved account details will be used for the payout.</p>
                <div className="mt-3 flex flex-wrap gap-2"><Button type="button" size="sm" variant="outline" onClick={() => setUseDifferentBank(true)}>Use a different account</Button><Link href="/farmer/settings" className="inline-flex items-center rounded-md px-2 text-xs font-semibold text-emerald-800 hover:underline">Manage saved bank details</Link></div>
              </div>
            ) : (
              <div className="space-y-3 rounded-lg border p-3">
                <div className="flex items-center justify-between"><p className="text-sm font-semibold">Payout account details</p>{payoutBankConfigured && <Button type="button" size="sm" variant="ghost" onClick={() => setUseDifferentBank(false)}>Use saved account</Button>}</div>
                <div><label className="mb-1 block text-xs font-medium text-gray-600">Account holder name</label><Input value={accountHolder} onChange={(e) => setAccountHolder(e.target.value)} placeholder="Name on account" /></div>
                <div><label className="mb-1 block text-xs font-medium text-gray-600">Account number</label><Input value={accountNumber} onChange={(e) => setAccountNumber(e.target.value)} placeholder="Enter account number" /></div>
                <div className="grid grid-cols-2 gap-3"><div><label className="mb-1 block text-xs font-medium text-gray-600">IFSC code</label><Input value={ifsc} onChange={(e) => setIfsc(e.target.value)} placeholder="e.g. HDFC0001234" /></div><div><label className="mb-1 block text-xs font-medium text-gray-600">Bank name</label><Input value={bankName} onChange={(e) => setBankName(e.target.value)} placeholder="Bank name" /></div></div>
                <p className="text-xs text-slate-500">This alternate account is used for this withdrawal. Save a default account in Farmer Settings to reuse it next time.</p>
              </div>
            )}
          </div>

          {withdraw.isError && (
            <p className="text-sm text-red-600">{(withdraw.error as any)?.message || "Withdrawal failed. Please try again."}</p>
          )}

          <div className="flex justify-end gap-2 pt-2">
            <Button variant="outline" onClick={() => setWithdrawOpen(false)}>
              Cancel
            </Button>
            <Button
              disabled={!canWithdraw || (payoutBankConfigured && !useDifferentBank && !savedAccountConfirmed) || ((!payoutBankConfigured || useDifferentBank) && (!accountHolder || !accountNumber || !ifsc)) || withdraw.isPending}
              onClick={() =>
                withdraw.mutate({
                  amount: withdrawAmount,
                  bankAccount: activeBankAccount,
                })
              }
            >
              {withdraw.isPending ? (
                <>
                  <Loader2 className="mr-2 h-4 w-4 animate-spin" />
                  Submitting...
                </>
              ) : (
                "Submit Request"
              )}
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
