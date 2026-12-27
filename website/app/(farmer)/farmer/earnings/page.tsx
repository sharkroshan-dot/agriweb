"use client";

import { useState } from "react";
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
  const [settlementFilter, setSettlementFilter] = useState("all");
  const [settlementSearch, setSettlementSearch] = useState("");
  const [selectedSettlement, setSelectedSettlement] = useState<any>(null);
  const queryClient = useQueryClient();

  const { data, isLoading } = useQuery({
    queryKey: ["farmerEarnings"],
    queryFn: () => api.get("/farmers/me/earnings"),
  });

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
          <Card key={key}>
            <CardContent className="flex items-center justify-between p-5">
              <div>
                <p className="text-sm text-gray-500">{label}</p>
                <p className="text-xl font-bold">{formatPrice(earnings[key] ?? 0)}</p>
              </div>
              <IndianRupee className="h-5 w-5 text-gray-300" />
            </CardContent>
          </Card>
        ))}
      </div>

      <Card>
        <CardHeader>
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div><CardTitle>Settlement Breakdown & Status</CardTitle><CardDescription>Review your product value, commission, collection cost and net settlement.</CardDescription></div>
            <Button type="button" variant="outline" size="sm" onClick={() => {
              const rows = [["Settlement ID","Order ID","Date","Net Amount","Status"], ...filteredSettlements.map((s: any) => [s.settlementId || s.id || "", s.orderId || "", s.createdAt || "", s.amount ?? s.netAmount ?? 0, s.status || "pending"])];
              const csv = rows.map((row) => row.map((v) => '"' + String(v).replace(/"/g, '""') + '"').join(",")).join("\n");
              const url = URL.createObjectURL(new Blob([csv], { type: "text/csv;charset=utf-8" }));
              const link = document.createElement("a"); link.href = url; link.download = "farmer-settlement-statement.csv"; link.click(); URL.revokeObjectURL(url);
            }} disabled={!filteredSettlements.length}><Download className="mr-2 h-4 w-4" />Export statement</Button>
          </div>
        </CardHeader>
        <CardContent className="space-y-4">
          <div className="grid gap-3 sm:grid-cols-[1fr_180px]">
            <div className="relative"><Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" /><Input value={settlementSearch} onChange={(e) => setSettlementSearch(e.target.value)} placeholder="Search order or settlement ID" className="pl-9" /></div>
            <select value={settlementFilter} onChange={(e) => setSettlementFilter(e.target.value)} className="h-10 rounded-md border border-input bg-background px-3 text-sm">
              <option value="all">All statuses</option><option value="pending">Pending</option><option value="approved">Approved</option><option value="processing">Processing</option><option value="paid">Paid</option><option value="completed">Completed</option><option value="failed">Failed</option>
            </select>
          </div>
          {filteredSettlements.length === 0 ? <div className="py-8 text-center text-sm text-muted-foreground">No matching settlements. Settlement records appear after payment reconciliation.</div> : (
            <div className="space-y-3">
              {filteredSettlements.map((s: any, i: number) => <div key={s.id || s.settlementId || s.orderId || i} className="rounded-lg border p-3">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <div><p className="text-sm font-semibold">{s.settlementId || s.id || "Settlement"} · {formatPrice(s.amount ?? s.netAmount ?? 0)}</p><p className="text-xs text-muted-foreground">Order {s.orderId || "—"} · {formatDate(s.createdAt)}</p></div>
                  <Badge variant={["paid","completed"].includes(String(s.status).toLowerCase()) ? "success" : s.status === "failed" ? "destructive" : "warning"} className="capitalize">{s.status || "pending"}</Badge>
                </div>
                <div className="mt-3 grid gap-2 rounded-md bg-muted/40 p-3 text-xs sm:grid-cols-4">
                  <div><p className="text-muted-foreground">Original product value</p><p className="font-semibold">{s.grossAmount ?? s.productValue ?? s.originalProductValue ?? "Not supplied"}</p></div>
                  <div><p className="text-muted-foreground">5% commission</p><p className="font-semibold">{s.commissionAmount ?? s.platformCommission ?? "Not supplied"}</p></div>
                  <div><p className="text-muted-foreground">Collection cost share</p><p className="font-semibold">{s.collectionCostShare ?? s.farmCollectionCost ?? "Not supplied"}</p></div>
                  <div><p className="text-muted-foreground">Net payable</p><p className="font-semibold text-emerald-700">{formatPrice(s.amount ?? s.netAmount ?? 0)}</p></div>
                </div>
                <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-muted-foreground"><span><Truck className="mr-1 inline h-3 w-3" />Trip: {s.tripId || s.collectionTripId || "Not linked"}</span><Button type="button" size="sm" variant="ghost" onClick={() => setSelectedSettlement(s)}><Eye className="mr-1 h-4 w-4" />View details</Button></div>
              </div>)}
            </div>
          )}
        </CardContent>
      </Card>
      {selectedSettlement && <Dialog open={!!selectedSettlement} onOpenChange={(open) => !open && setSelectedSettlement(null)}><DialogContent><DialogHeader><DialogTitle>Settlement details</DialogTitle><DialogDescription>Order {selectedSettlement.orderId || "—"}</DialogDescription></DialogHeader><div className="space-y-3 text-sm">
        <div className="flex justify-between"><span>Original product value</span><strong>{formatPrice(selectedSettlement.grossAmount ?? selectedSettlement.productValue ?? selectedSettlement.originalProductValue ?? 0)}</strong></div>
        <div className="flex justify-between"><span>AgriConnect commission</span><strong>{formatPrice(selectedSettlement.commissionAmount ?? selectedSettlement.platformCommission ?? 0)}</strong></div>
        <div className="flex justify-between"><span>Farm collection cost share</span><strong>{formatPrice(selectedSettlement.collectionCostShare ?? selectedSettlement.farmCollectionCost ?? 0)}</strong></div>
        <div className="flex justify-between"><span>Net settlement</span><strong className="text-emerald-700">{formatPrice(selectedSettlement.amount ?? selectedSettlement.netAmount ?? 0)}</strong></div>
        <div className="flex justify-between"><span>Payment reference</span><span>{selectedSettlement.paymentId || selectedSettlement.payoutId || "Not available"}</span></div>
        <div className="flex justify-between"><span>Collection trip</span><span>{selectedSettlement.tripId || selectedSettlement.collectionTripId || "Not linked"}</span></div>
      </div></DialogContent></Dialog>}
      <Card>
        <CardHeader>
          <CardTitle>Transaction History</CardTitle>
          <CardDescription>Wallet credits, debits and withdrawals. Order settlement amounts are shown separately above.</CardDescription>
        </CardHeader>
        <CardContent>
          {transactions.length === 0 ? (
            <p className="py-6 text-center text-sm text-gray-500">
              No transactions yet. Your sale earnings will appear here after orders are paid.
            </p>
          ) : (
            <div className="divide-y">
              {transactions.map((t: any, i: number) => {
                const isCredit = t.type === "credit";
                return (
                  <div key={i} className="flex items-center justify-between gap-3 py-3">
                    <div className="flex items-center gap-3 min-w-0">
                      <div
                        className={cn(
                          "flex h-10 w-10 shrink-0 items-center justify-center rounded-full",
                          isCredit ? "bg-emerald-100 text-emerald-600" : "bg-red-100 text-red-600"
                        )}
                      >
                        {isCredit ? (
                          <TrendingUp className="h-5 w-5" />
                        ) : (
                          <ArrowDownToLine className="h-5 w-5" />
                        )}
                      </div>
                      <div className="min-w-0">
                        <p className="truncate text-sm font-medium">{t.description || (isCredit ? "Earnings" : "Withdrawal")}</p>
                        <p className="text-xs text-gray-500">{formatDate(t.createdAt)}</p>
                      </div>
                    </div>
                    <div className="flex items-center gap-2">
                      <span className={cn("text-sm font-bold", isCredit ? "text-emerald-600" : "text-red-600")}>
                        {isCredit ? "+" : "-"}{formatPrice(t.amount ?? 0)}
                      </span>
                      <Badge variant={isCredit ? "default" : "secondary"} className="px-2 py-0 text-[10px]">
                        {isCredit ? "Credit" : "Debit"}
                      </Badge>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Withdrawal History</CardTitle>
          <CardDescription>Funds transferred to your bank account or UPI via RazorpayX</CardDescription>
        </CardHeader>
        <CardContent>
          {withdrawals.length === 0 ? (
            <p className="py-6 text-center text-sm text-gray-500">
              No withdrawals yet. Use "Withdraw to Bank" above to transfer your balance.
            </p>
          ) : (
            <div className="divide-y">
              {withdrawals.map((w: any, i: number) => (
                <div key={w.id || i} className="flex items-center justify-between gap-3 py-3">
                  <div className="flex items-center gap-3 min-w-0">
                    <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-purple-100 text-purple-600">
                      <ArrowUpRight className="h-5 w-5" />
                    </div>
                    <div className="min-w-0">
                      <p className="text-sm font-bold">{formatPrice(w.amount ?? 0)}</p>
                      <p className="text-xs text-gray-500">
                        {withdrawalMethod(w.bankAccount)} • {formatDate(w.createdAt)}
                        {w.simulated ? " • (simulated)" : ""}
                      </p>
                    </div>
                  </div>
                  <Badge variant={withdrawalBadgeVariant(w.status)} className="px-2 py-0 text-[10px] capitalize">
                    {w.status}
                  </Badge>
                </div>
              ))}
            </div>
          )}
        </CardContent>
      </Card>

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
              <Input
                type="number"
                min={100}
                value={amount}
                onChange={(e) => setAmount(e.target.value)}
                placeholder="Enter amount"
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-gray-600">Account Holder Name</label>
              <Input value={accountHolder} onChange={(e) => setAccountHolder(e.target.value)} placeholder="Name on account" />
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-gray-600">Account Number</label>
              <Input value={accountNumber} onChange={(e) => setAccountNumber(e.target.value)} placeholder="Bank account number" />
            </div>
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className="mb-1 block text-xs font-medium text-gray-600">IFSC Code</label>
                <Input value={ifsc} onChange={(e) => setIfsc(e.target.value)} placeholder="e.g. HDFC0001234" />
              </div>
              <div>
                <label className="mb-1 block text-xs font-medium text-gray-600">Bank Name</label>
                <Input value={bankName} onChange={(e) => setBankName(e.target.value)} placeholder="Bank name" />
              </div>
            </div>
          </div>

          {withdraw.isError && (
            <p className="text-sm text-red-600">{(withdraw.error as any)?.message || "Withdrawal failed. Please try again."}</p>
          )}

          <div className="flex justify-end gap-2 pt-2">
            <Button variant="outline" onClick={() => setWithdrawOpen(false)}>
              Cancel
            </Button>
            <Button
              disabled={!canWithdraw || !accountHolder || !accountNumber || !ifsc || withdraw.isPending}
              onClick={() =>
                withdraw.mutate({
                  amount: withdrawAmount,
                  bankAccount: {
                    accountHolder,
                    accountNumber,
                    ifsc,
                    bankName,
                  },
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
