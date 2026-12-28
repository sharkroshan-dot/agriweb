"use client";

import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../../lib/api/client";
import { Card, CardContent, CardHeader, CardTitle } from "../../../components/ui/card";
import { Button } from "../../../components/ui/button";
import { Input } from "../../../components/ui/input";
import { Badge } from "../../../components/ui/badge";
import toast from "react-hot-toast";

const money = (value: number) => "₹" + Number(value || 0).toLocaleString("en-IN", { maximumFractionDigits: 2 });
const readPayload = (value: any) => value?.data?.data ?? value?.data ?? value ?? {};

export default function DeliveryPartnerPaymentsPage() {
  const [selectedPartnerId, setSelectedPartnerId] = useState("");
  const [search, setSearch] = useState("");
  const [selectedTripId, setSelectedTripId] = useState("");
  const [amount, setAmount] = useState("");
  const [method, setMethod] = useState("bank_transfer");
  const [paymentReference, setPaymentReference] = useState("");
  const [lastCashReceipt, setLastCashReceipt] = useState<any>(null);
  const [paymentDate, setPaymentDate] = useState(new Date().toISOString().slice(0, 10));
  const [recipientUpiId, setRecipientUpiId] = useState("");
  const [recipientBank, setRecipientBank] = useState({ accountHolderName: "", bankName: "", accountNumber: "", ifscCode: "" });
  const [notes, setNotes] = useState("");
  const [requestNotes, setRequestNotes] = useState("");
  const [bank, setBank] = useState({ accountHolderName: "", bankName: "", accountNumber: "", ifscCode: "" });
  const [useDifferentBank, setUseDifferentBank] = useState(false);
  const [confirmAccountNumber, setConfirmAccountNumber] = useState("");
  const [fundingRequestAmount, setFundingRequestAmount] = useState("");
  const qc = useQueryClient();

  const settlements = useQuery({ queryKey: ["warehouseFarmCollectionSettlements"], queryFn: () => api.get("/warehouse/me/finance/farm-collection-settlements") });
  const finance = useQuery({ queryKey: ["warehousePartnerFinance"], queryFn: () => api.get("/warehouse/me/finance/summary") });
  const reports = useQuery({ queryKey: ["warehouseFinanceReports"], queryFn: () => api.get("/warehouse/me/finance/reports") });
  const bankQuery = useQuery({ queryKey: ["warehousePayoutBankAccount"], queryFn: () => api.get("/warehouse/me/finance/bank-account") });

  const settlementData = readPayload(settlements.data);
  const financeData = readPayload(finance.data);
  const reportData = readPayload(reports.data);
  const bankData = readPayload(bankQuery.data);
  const savedBank = bankData.bankAccount || {};
  const trips = Array.isArray(settlementData.trips) ? settlementData.trips : [];
  const reportsList = Array.isArray(reportData.reports) ? reportData.reports : [];
  const summary = settlementData.summary || {};
  const availableFunding = Number(financeData.availableFunding || 0);
  const totalOutstanding = Number(summary.totalOutstanding || 0);
  const fundingRequired = Math.max(0, totalOutstanding - availableFunding);

  const partners = useMemo(() => {
    const grouped = new Map<string, any>();
    for (const trip of trips) {
      const key = String(trip.deliveryPartnerId || trip.deliveryPartnerName || trip.id);
      const current = grouped.get(key) || { id: key, name: trip.deliveryPartnerName || "Delivery partner", trips: [], earnings: 0, paid: 0, balance: 0, unknownEarnings: 0 };
      current.trips.push(trip);
      if (trip.earningAvailable) {
        current.earnings += Number(trip.earnedAmount || 0);
        current.balance += Number(trip.remainingBalance || 0);
      } else current.unknownEarnings += 1;
      current.paid += Number(trip.paidAmount || 0);
      grouped.set(key, current);
    }
    return Array.from(grouped.values()).sort((a, b) => b.balance - a.balance);
  }, [trips]);

  const filteredPartners = partners.filter((partner) =>
    String(partner.name).toLowerCase().includes(search.toLowerCase()) ||
    String(partner.id).toLowerCase().includes(search.toLowerCase())
  );
  const selectedPartner = partners.find((partner) => partner.id === selectedPartnerId) || null;
  const selectedTrip = selectedPartner?.trips.find((trip: any) => trip.id === selectedTripId) || null;
  const paymentScope = selectedTrip ? "trip" : "overall";
  const paymentTargetBalance = paymentScope === "trip" ? Number(selectedTrip?.remainingBalance || 0) : Number(selectedPartner?.balance || 0);
  const paymentTargetTrips = paymentScope === "trip" ? (selectedTrip ? [selectedTrip] : []) : (selectedPartner?.trips || []).filter((trip: any) => Number(trip.remainingBalance || 0) > 0).sort((a: any, b: any) => new Date(a.routeDate || 0).getTime() - new Date(b.routeDate || 0).getTime());
  const availableForSelectedPayment = Math.max(0, Math.min(availableFunding, paymentTargetBalance));
  const enteredPaymentAmount = Number(amount || 0);
  const remainingPartnerBalancePreview = Math.max(0, paymentTargetBalance - (enteredPaymentAmount > 0 && enteredPaymentAmount <= availableForSelectedPayment ? enteredPaymentAmount : 0));
  const remainingWarehouseFundingPreview = Math.max(0, availableFunding - (enteredPaymentAmount > 0 && enteredPaymentAmount <= availableForSelectedPayment ? enteredPaymentAmount : 0));
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["warehouseFarmCollectionSettlements"] });
    qc.invalidateQueries({ queryKey: ["warehousePartnerFinance"] });
    qc.invalidateQueries({ queryKey: ["warehousePartnerPayouts"] });
    qc.invalidateQueries({ queryKey: ["warehouseFinanceReports"] });
    qc.invalidateQueries({ queryKey: ["warehousePayoutBankAccount"] });
  };

  const saveBank = useMutation({
    mutationFn: () => api.put("/warehouse/me/finance/bank-account", {
      accountHolderName: bank.accountHolderName.trim(),
      bankName: bank.bankName.trim(),
      accountNumber: bank.accountNumber.trim(),
      ifscCode: bank.ifscCode.trim().toUpperCase(),
    }),
    onSuccess: () => { toast.success("Warehouse bank details saved for Admin verification"); qc.invalidateQueries({ queryKey: ["warehousePayoutBankAccount"] }); },
    onError: (error: any) => toast.error(error?.response?.data?.detail || "Could not save bank details"),
  });

  const submitFunding = useMutation({
    mutationFn: () => api.post("/warehouse/me/finance/report", {
      requestedAmount: requestedFundingAmount,
      category: "farm_collection_trip",
      notes: requestNotes.trim() || "Farm collection delivery-partner settlement funding request",
    }),
    onSuccess: () => { toast.success("Farm collection funding request sent to Admin"); setRequestNotes(""); refresh(); },
    onError: (error: any) => toast.error(error?.response?.data?.detail || "Could not submit funding request"),
  });

  const recordPayment = useMutation({
    mutationFn: async () => {
      if (!selectedPartner) throw new Error("Select a delivery partner");
      if (paymentScope === "trip" && !selectedTrip) throw new Error("Select a completed farm collection trip");
      const requested = Number(amount);
      if (!(requested > 0) || requested > paymentTargetBalance + 0.001) throw new Error("Enter an amount within the outstanding balance");
      if (method !== "cash" && paymentReference.trim().length < 3) throw new Error(method === "bank_transfer" ? "Enter the successful bank UTR / transaction reference after transferring the money." : "Enter the successful UPI transaction reference after payment.");
      const cashReceiptNumber = method === "cash" ? (paymentReference.trim() || ("CASH-" + Date.now())) : "";
      if (requested > availableFunding + 0.001) throw new Error("Available warehouse funding is " + money(availableFunding) + ". Reduce the payment amount or request additional funding from Admin.");
      let remaining = requested;
      const allocations: Array<{ trip: any; amount: number }> = [];
      for (const trip of paymentTargetTrips) {
        const balance = Number(trip.remainingBalance || 0);
        if (balance <= 0) continue;
        const part = Math.min(balance, remaining);
        if (part > 0) allocations.push({ trip, amount: Math.round(part * 100) / 100 });
        remaining = Math.round((remaining - part) * 100) / 100;
        if (remaining <= 0.001) break;
      }
      if (remaining > 0.001) throw new Error("The selected trips do not have enough payable balance to cover this amount");
      const results = [];
      for (const [allocationIndex, item] of allocations.entries()) {
        const allocationReference = method === "cash" ? (allocations.length > 1 ? cashReceiptNumber + "-" + String(allocationIndex + 1).padStart(2, "0") : cashReceiptNumber) : paymentReference.trim();
        const result = await api.post("/warehouse/me/finance/payouts", {
          deliveryPartnerId: String(item.trip.deliveryPartnerId || selectedPartner.id || ""),
          amount: item.amount,
          category: "farm_collection_trip",
          referenceType: "pickup_route",
          referenceId: item.trip.id,
          paymentMethod: method,
          paymentReference: allocationReference,
          paymentDate,
          recipientUpiId: method === "upi" ? recipientUpiId.trim() : undefined,
          recipientAccountHolderName: method === "bank_transfer" ? recipientBank.accountHolderName.trim() : undefined,
          recipientBankName: method === "bank_transfer" ? recipientBank.bankName.trim() : undefined,
          recipientAccountNumber: method === "bank_transfer" ? recipientBank.accountNumber.trim() : undefined,
          recipientIfscCode: method === "bank_transfer" ? recipientBank.ifscCode.trim().toUpperCase() : undefined,
          notes: [notes.trim(), paymentScope === "overall" ? "Overall partner settlement allocation" : "Individual trip settlement"].filter(Boolean).join(" · ") || undefined,
        });
        results.push(result);
      }
      return { results, count: allocations.length, receiptNumber: method === "cash" ? cashReceiptNumber : "", paidAmount: requested, partnerName: selectedPartner.name, partnerId: selectedPartner.id, paymentDate, tripIds: allocations.map((item) => item.trip.id), remarks: notes.trim() };
    },
    onSuccess: (result) => { if (method === "cash") setLastCashReceipt({ receiptNumber: result.receiptNumber, amount: result.paidAmount, partnerName: result.partnerName, partnerId: result.partnerId, paymentDate: result.paymentDate, tripIds: result.tripIds, remarks: result.remarks }); const receipt = method === "cash" ? " Cash receipt: " + result.receiptNumber + "." : ""; toast.success((paymentScope === "overall" ? "Partial payment allocated across " + result.count + " trip(s)." : "Partial trip payment recorded.") + receipt + " Remaining balance will be refreshed."); setAmount(""); setPaymentReference(""); setNotes(""); refresh(); },
    onError: (error: any) => { refresh(); toast.error(error?.response?.data?.detail || error?.message || "Payment could not be completed. Refresh balances before retrying."); },
  });

  const loading = settlements.isLoading || finance.isLoading;
  const error = settlements.isError || finance.isError;
  const latestReport = reportsList[0];
  const requestStatus = latestReport?.status || "No request submitted";
  const bankReady = Boolean(savedBank.accountHolderName && savedBank.accountNumber && savedBank.ifscCode);
  const savedAccountConfirmed = bankReady && confirmAccountNumber.trim() === String(savedBank.accountNumber).trim();
  const requestedFundingAmount = Number(fundingRequestAmount || fundingRequired);
  const fundingAmountValid = requestedFundingAmount > 0 && requestedFundingAmount <= fundingRequired + 0.001;
  const fundingCanBeRequested = bankReady && savedAccountConfirmed && fundingAmountValid && fundingRequired > 0 && !loading && !error && !finance.isError && Number(summary.earningUnavailableCount || 0) === 0;

  return (
    <div className="space-y-5">
      {lastCashReceipt && <><style>{'@media print { body * { visibility: hidden !important; } #warehouse-cash-receipt, #warehouse-cash-receipt * { visibility: visible !important; } #warehouse-cash-receipt { display: block !important; position: absolute; left: 0; top: 0; width: 100%; padding: 24px; color: #111 !important; background: #fff !important; } }'}</style><section id="warehouse-cash-receipt" className="hidden print:block rounded-lg border border-slate-300 bg-white p-6 text-slate-900"><h1 className="text-2xl font-bold">AgriConnect — Cash Payment Receipt</h1><p className="mt-2 text-sm">Receipt No: <strong>{lastCashReceipt.receiptNumber}</strong></p><div className="my-4 border-t border-slate-300" /><p>Delivery Partner: <strong>{lastCashReceipt.partnerName}</strong></p><p>Partner ID: {lastCashReceipt.partnerId}</p><p>Amount paid: <strong>{money(lastCashReceipt.amount)}</strong></p><p>Payment method: Cash</p><p>Payment date: {lastCashReceipt.paymentDate}</p><p>Related trip(s): {lastCashReceipt.tripIds.join(", ")}</p>{lastCashReceipt.remarks && <p>Remarks: {lastCashReceipt.remarks}</p>}<div className="mt-12 grid grid-cols-2 gap-10"><p>Warehouse representative signature: __________________</p><p>Delivery partner signature: __________________</p></div><p className="mt-8 text-xs">Internal receipt reference generated by AgriConnect. Retain signed copy as proof of cash handover.</p></section></>}
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold">Farm Collection Settlements</h1>
          <p className="text-sm text-muted-foreground">Select a delivery partner, review all completed trips and pay by cash or online transfer after Admin funding is received.</p>
        </div>
        <Badge variant="secondary">Farm collection only</Badge>
      </header>

      {error && <div role="alert" className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-rose-200 bg-rose-50 p-3 text-sm text-rose-800">
        <span>Farm collection settlement or warehouse funding data could not be loaded. Totals are not treated as zero.</span>
        <Button size="sm" variant="outline" onClick={() => { settlements.refetch(); finance.refetch(); reports.refetch(); }}>Retry</Button>
      </div>}
      {loading && <div className="rounded-lg border bg-muted/30 p-3 text-sm text-muted-foreground">Loading completed farm collection trips and funding balance…</div>}

      <section className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
        <Card><CardContent className="p-4"><p className="text-sm text-muted-foreground">Delivery partners</p><p className="mt-1 text-2xl font-semibold">{loading ? "Loading…" : error ? "Unavailable" : partners.length}</p></CardContent></Card>
        <Card><CardContent className="p-4"><p className="text-sm text-muted-foreground">Total farm collection earnings</p><p className="mt-1 text-2xl font-semibold">{loading ? "Loading…" : error ? "Unavailable" : money(summary.totalEarnings)}</p></CardContent></Card>
        <Card><CardContent className="p-4"><p className="text-sm text-muted-foreground">Paid to partners</p><p className="mt-1 text-2xl font-semibold text-emerald-700">{loading ? "Loading…" : error ? "Unavailable" : money(summary.totalPaid)}</p></CardContent></Card>
        <Card><CardContent className="p-4"><p className="text-sm text-muted-foreground">Total to pay</p><p className="mt-1 text-2xl font-semibold text-amber-700">{loading ? "Loading…" : error ? "Unavailable" : money(summary.totalOutstanding)}</p></CardContent></Card>
        <Card><CardContent className="p-4"><p className="text-sm text-muted-foreground">Available warehouse funding</p><p className="mt-1 text-2xl font-semibold text-sky-700">{finance.isLoading ? "Loading…" : finance.isError ? "Unavailable" : money(availableFunding)}</p></CardContent></Card>
      </section>

      <Card className="border-violet-200 dark:border-violet-900">
        <CardHeader className="pb-3"><CardTitle className="flex flex-wrap items-center justify-between gap-2">Request Farm Collection Funding from Admin <Badge variant="secondary">Before partner payment</Badge></CardTitle></CardHeader>
        <CardContent className="space-y-4">
          <div className="grid gap-3 sm:grid-cols-3">
            <div className="rounded-lg bg-muted/50 p-3"><p className="text-xs text-muted-foreground">All partner balances to pay</p><p className="mt-1 text-xl font-semibold">{loading ? "Loading…" : error ? "Unavailable" : money(totalOutstanding)}</p></div>
            <div className="rounded-lg bg-muted/50 p-3"><p className="text-xs text-muted-foreground">Available warehouse balance</p><p className="mt-1 text-xl font-semibold">{finance.isLoading || finance.isError ? "Unavailable" : money(availableFunding)}</p></div>
            <div className="rounded-lg border border-violet-300 bg-violet-50 p-3 dark:bg-violet-950/20"><p className="text-xs text-muted-foreground">Funding required</p><p className="mt-1 text-2xl font-bold text-violet-800 dark:text-violet-300">{loading || finance.isLoading ? "Loading…" : error || finance.isError ? "Unavailable" : money(fundingRequired)}</p><p className="text-xs text-muted-foreground">Total to pay − available balance</p></div>
          </div>

          <div className="rounded-lg border p-3 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div><p className="font-semibold text-sm">Warehouse bank account for Admin transfer</p><p className="text-xs text-muted-foreground">Use the same secure saved-account confirmation flow as Farmer → Earnings → Withdraw to Bank.</p></div>
              <Badge variant={savedBank.verificationStatus === "verified" ? "success" : bankReady ? "warning" : "secondary"}>{savedBank.verificationStatus || (bankReady ? "Pending verification" : "Not added")}</Badge>
            </div>
            {bankQuery.isLoading ? <p className="text-sm text-muted-foreground">Loading bank details…</p> : bankReady && !useDifferentBank ? (
              <div className="rounded-lg border border-emerald-200 bg-emerald-50/60 p-4 dark:bg-emerald-950/10">
                <div className="flex items-center justify-between gap-2"><p className="text-sm font-semibold">Saved warehouse payout account</p><Badge variant="success">Selected</Badge></div>
                <p className="mt-2 text-sm font-semibold">{savedBank.accountHolderName}</p>
                <p className="text-sm text-muted-foreground">{savedBank.bankName} · Account •••• {String(savedBank.accountNumber).slice(-4)}</p>
                <p className="text-xs text-muted-foreground">IFSC: {savedBank.ifscCode}</p>
                <label className="mt-3 block text-xs font-medium">Re-enter account number to confirm
                  <Input type="password" inputMode="numeric" autoComplete="off" value={confirmAccountNumber} onChange={(e) => setConfirmAccountNumber(e.target.value)} placeholder="Enter saved account number" />
                </label>
                {confirmAccountNumber && !savedAccountConfirmed && <p className="text-xs text-rose-600">Account number does not match the saved account.</p>}
                {savedAccountConfirmed && <p className="text-xs text-emerald-700">Bank account confirmed.</p>}
                <Button type="button" size="sm" variant="outline" className="mt-3" onClick={() => { setUseDifferentBank(true); setConfirmAccountNumber(""); setBank({ accountHolderName: "", bankName: "", accountNumber: "", ifscCode: "" }); }}>Use a different account</Button>
              </div>
            ) : (
              <div className="space-y-3 rounded-lg border p-3">
                <div className="flex items-center justify-between gap-2"><p className="text-sm font-semibold">Bank account details</p>{bankReady && <Button type="button" size="sm" variant="ghost" onClick={() => setUseDifferentBank(false)}>Use saved account</Button>}</div>
                <div className="grid gap-3 sm:grid-cols-2">
                  <label className="block text-xs font-medium">Account holder name<Input value={bank.accountHolderName} onChange={(e) => setBank({ ...bank, accountHolderName: e.target.value })} placeholder="Name as per bank account" /></label>
                  <label className="block text-xs font-medium">Bank name<Input value={bank.bankName} onChange={(e) => setBank({ ...bank, bankName: e.target.value })} placeholder="Bank name" /></label>
                  <label className="block text-xs font-medium">Account number<Input value={bank.accountNumber} onChange={(e) => setBank({ ...bank, accountNumber: e.target.value })} placeholder="Bank account number" /></label>
                  <label className="block text-xs font-medium">IFSC code<Input value={bank.ifscCode} onChange={(e) => setBank({ ...bank, ifscCode: e.target.value.toUpperCase() })} placeholder="11-character IFSC" maxLength={11} /></label>
                </div>
                <p className="text-xs text-muted-foreground">Save the new account before requesting funding. Admin will receive the saved account details with the request.</p>
                <Button size="sm" variant="outline" disabled={saveBank.isPending || !bank.accountHolderName.trim() || !bank.bankName.trim() || bank.accountNumber.trim().length < 6 || !/^[A-Z]{4}0[A-Z0-9]{6}$/.test(bank.ifscCode.trim().toUpperCase())} onClick={() => saveBank.mutate()}>{saveBank.isPending ? "Saving…" : "Save bank details"}</Button>
              </div>
            )}
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-[minmax(0,0.9fr)_minmax(0,1.1fr)_auto] sm:items-end">
            <label className="flex min-w-0 flex-col gap-1 text-sm font-medium">
              <span>Funding request amount (₹)</span>
              <Input className="w-full" type="number" min="1" max={fundingRequired} step="0.01" value={fundingRequestAmount || (fundingRequired > 0 ? String(fundingRequired) : "")} onChange={(event) => setFundingRequestAmount(event.target.value)} placeholder="Enter amount to request" />
              <span className="min-h-4 text-xs font-normal text-muted-foreground">Maximum required: {money(fundingRequired)}</span>
            </label>
            <label className="flex min-w-0 flex-col gap-1 text-sm font-medium">
              <span>Request notes (optional)</span>
              <Input className="w-full" value={requestNotes} onChange={(event) => setRequestNotes(event.target.value)} placeholder="Settlement period or supporting note" />
              <span className="min-h-4 text-xs font-normal text-transparent" aria-hidden="true">.</span>
            </label>
            <Button className="w-full sm:w-auto" disabled={submitFunding.isPending || !fundingCanBeRequested} onClick={() => submitFunding.mutate()}>
              {submitFunding.isPending ? "Sending request…" : "Request " + money(requestedFundingAmount) + " from Admin"}
            </Button>
          </div>
          {!bankReady && <p className="text-sm text-amber-700">Add and save the warehouse bank account before submitting a funding request.</p>}
          {bankReady && !savedAccountConfirmed && !useDifferentBank && <p className="text-sm text-amber-700">Confirm the saved bank account number, as in the Farmer withdrawal flow, before requesting Admin funding.</p>}
          {useDifferentBank && <p className="text-sm text-amber-700">Save the alternate bank account first, then confirm its saved account number to submit the request.</p>}
          {Number(summary.earningUnavailableCount || 0) > 0 && <p className="text-sm text-amber-700">Funding request is paused because {summary.earningUnavailableCount} completed trip(s) do not have a valid earning amount.</p>}
          {fundingRequired <= 0 && !loading && !error && <p className="text-sm text-emerald-700">Available warehouse funding covers the current farm collection balance. No additional funding request is required.</p>}
          <div className="flex flex-wrap items-center justify-between gap-2 border-t pt-3 text-sm">
            <div><p className="font-medium">Latest Admin request</p><p className="text-muted-foreground">{latestReport ? money(latestReport.requestedAmount) + " · " + new Date(latestReport.submittedAt || latestReport.createdAt).toLocaleString("en-IN") : "No funding request recorded yet"}</p></div>
            <Badge variant={latestReport?.fundedAmount > 0 ? "success" : "secondary"}>{latestReport?.fundedAmount > 0 ? "Funding received: " + money(latestReport.fundedAmount) : requestStatus}</Badge>
          </div>
          {latestReport?.bankAccount?.accountNumber && <p className="text-xs text-muted-foreground">Bank account submitted: {latestReport.bankAccount.bankName} · A/C ending {String(latestReport.bankAccount.accountNumber).slice(-4)} · IFSC {latestReport.bankAccount.ifscCode}</p>}
          <p className="text-xs text-muted-foreground">Payments stay locked until Admin approves and transfers funding into the warehouse ledger. This request is for Farm Collection only.</p>
        </CardContent>
      </Card>

      <div className="grid gap-4 xl:grid-cols-[minmax(240px,0.75fr)_minmax(0,1.45fr)_minmax(300px,1fr)]">
        <Card className="min-w-0">
          <CardHeader className="space-y-3 pb-3">
            <CardTitle>Delivery Partners ({partners.length})</CardTitle>
            <Input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search partner name or ID…" />
          </CardHeader>
          <CardContent className="space-y-2">
            {settlements.isLoading ? <p className="py-8 text-center text-sm text-muted-foreground">Loading partners…</p>
              : settlements.isError ? <p className="py-8 text-center text-sm text-rose-700">Partner balances unavailable.</p>
              : filteredPartners.length ? filteredPartners.map((partner) => (
                <button key={partner.id} type="button" onClick={() => { setSelectedPartnerId(partner.id); setSelectedTripId(""); setAmount(partner.balance > 0 ? String(partner.balance) : ""); setPaymentReference(""); }} className={"w-full rounded-lg border p-3 text-left transition-colors " + (selectedPartnerId === partner.id ? "border-emerald-500 bg-emerald-50 dark:bg-emerald-950/30" : "hover:bg-muted/50")}>
                  <span className="flex items-start justify-between gap-2">
                    <span className="min-w-0"><span className="block truncate font-semibold">{partner.name}</span><span className="mt-1 block text-xs text-muted-foreground">{partner.trips.length} completed farm trip(s)</span></span>
                    <Badge variant={partner.balance > 0 ? "warning" : "success"}>{money(partner.balance)} due</Badge>
                  </span>
                  <span className="mt-2 grid grid-cols-2 gap-2 border-t pt-2 text-xs">
                    <span><span className="block text-muted-foreground">Earned</span><strong>{money(partner.earnings)}</strong></span>
                    <span><span className="block text-muted-foreground">Paid</span><strong className="text-emerald-700">{money(partner.paid)}</strong></span>
                  </span>
                  {partner.unknownEarnings > 0 && <span className="mt-2 block text-xs text-amber-700">{partner.unknownEarnings} trip earning(s) unavailable</span>}
                </button>
              )) : <p className="py-8 text-center text-sm text-muted-foreground">No completed farm collection trips found.</p>}
          </CardContent>
        </Card>

        <Card className="min-w-0">
          <CardHeader><CardTitle>{selectedPartner ? selectedPartner.name + " · Completed Trips" : "Partner Trip Settlements"}</CardTitle></CardHeader>
          <CardContent>
            {!selectedPartner ? <div className="flex min-h-64 items-center justify-center text-center text-sm text-muted-foreground">Select a delivery partner from the left panel to view their completed trips and total amount payable.</div> : <div className="space-y-4">
              <div className="grid gap-2 sm:grid-cols-3">
                <div className="rounded-lg bg-muted/50 p-3"><p className="text-xs text-muted-foreground">Total earnings</p><p className="text-lg font-semibold">{money(selectedPartner.earnings)}</p></div>
                <div className="rounded-lg bg-muted/50 p-3"><p className="text-xs text-muted-foreground">Amount paid</p><p className="text-lg font-semibold text-emerald-700">{money(selectedPartner.paid)}</p></div>
                <div className="rounded-lg bg-amber-50 p-3 dark:bg-amber-950/20"><p className="text-xs text-muted-foreground">Total payable balance</p><p className="text-lg font-semibold text-amber-700">{money(selectedPartner.balance)}</p></div>
              </div>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="font-semibold text-sm">All completed Farm Collection trips ({selectedPartner.trips.length})</p>
                <Badge variant="secondary">{selectedPartner.unknownEarnings ? selectedPartner.unknownEarnings + " need review" : "Settlement calculated"}</Badge>
              </div>
              <div className="overflow-x-auto rounded-lg border">
                <table className="w-full min-w-[680px] text-sm">
                  <thead className="bg-muted/50 text-left text-xs text-muted-foreground"><tr><th className="p-3">Trip ID / Date</th><th className="p-3">Distance / Weight</th><th className="p-3 text-right">Earnings</th><th className="p-3 text-right">Paid</th><th className="p-3 text-right">Balance</th><th className="p-3">Status</th></tr></thead>
                  <tbody>
                    {selectedPartner.trips.map((trip: any) => <tr key={trip.id} className={"border-t cursor-pointer " + (selectedTripId === trip.id ? "bg-emerald-50 dark:bg-emerald-950/30" : "hover:bg-muted/30")} onClick={() => { setSelectedTripId(trip.id); setAmount(trip.remainingBalance > 0 ? String(trip.remainingBalance) : ""); setPaymentReference(""); }}>
                      <td className="p-3"><button type="button" className="text-left"><strong>{trip.routeNumber || trip.id}</strong><span className="block text-xs text-muted-foreground">{trip.routeDate ? new Date(trip.routeDate).toLocaleDateString("en-IN") : "Date not recorded"}</span></button></td>
                      <td className="p-3 text-xs">{trip.distanceKm != null ? Number(trip.distanceKm).toLocaleString("en-IN") + " km" : "—"}<span className="block text-muted-foreground">{trip.collectedWeightKg != null ? Number(trip.collectedWeightKg).toLocaleString("en-IN") + " kg" : "Weight unavailable"}</span></td>
                      <td className="p-3 text-right font-semibold">{trip.earnedAmount == null ? "—" : money(trip.earnedAmount)}</td>
                      <td className="p-3 text-right text-emerald-700">{money(trip.paidAmount)}</td>
                      <td className="p-3 text-right font-semibold text-amber-700">{trip.remainingBalance == null ? "—" : money(trip.remainingBalance)}</td>
                      <td className="p-3"><Badge variant={trip.paymentStatus === "paid" ? "success" : trip.paymentStatus === "partially_paid" ? "warning" : "secondary"}>{String(trip.paymentStatus || "unpaid").replaceAll("_", " ")}</Badge></td>
                    </tr>)}
                  </tbody>
                </table>
              </div>
            </div>}
          </CardContent>
        </Card>

        <Card className="min-w-0">
          <CardHeader><CardTitle>Operation Panel · {selectedTrip ? "Trip Payment" : "Overall Partner Payment"}</CardTitle></CardHeader>
          <CardContent className="space-y-3">
            {!selectedPartner ? <p className="py-8 text-center text-sm text-muted-foreground">Select a delivery partner to start an overall settlement payment.</p> : <>
              <div className="rounded-lg bg-emerald-50 p-3 dark:bg-emerald-950/20">
                <p className="font-semibold">{selectedPartner.name}</p>
                <p className="text-xs text-muted-foreground">{selectedPartner.trips.length} completed Farm Collection trips</p>
                <div className="mt-3 grid grid-cols-3 gap-1 text-xs">
                  <span>Total earned<strong className="mt-1 block">{money(selectedPartner.earnings)}</strong></span>
                  <span>Already paid<strong className="mt-1 block text-emerald-700">{money(selectedPartner.paid)}</strong></span>
                  <span>Balance<strong className="mt-1 block text-amber-700">{money(selectedPartner.balance)}</strong></span>
                </div>
              </div>
              {paymentScope === "overall" ? <div className="rounded-md border p-3 text-sm">
                <p className="font-medium">Overall partner settlement</p>
                <p className="mt-1 text-xs text-muted-foreground">Your payment will be allocated to the oldest unpaid completed trips first, then recorded against each trip. No trip selection is required.</p>
                <p className="mt-2 text-lg font-semibold text-amber-700">{money(selectedPartner.balance)} outstanding</p>
              </div> : selectedTrip ? <div className="rounded-md border p-3 text-sm">
                <p className="font-medium">Selected trip: {selectedTrip.routeNumber || selectedTrip.id}</p>
                <div className="mt-2 grid grid-cols-3 gap-1 text-xs"><span>Earned<strong className="block">{money(selectedTrip.earnedAmount)}</strong></span><span>Paid<strong className="block text-emerald-700">{money(selectedTrip.paidAmount)}</strong></span><span>Balance<strong className="block text-amber-700">{money(selectedTrip.remainingBalance)}</strong></span></div>
              </div> : <p className="rounded-md border p-3 text-sm text-muted-foreground">Select a trip in the middle panel. The overall payment mode is available without selecting a trip.</p>}
              <div className="grid grid-cols-2 gap-2 rounded-lg border bg-muted/30 p-3">
                <div><p className="text-xs text-muted-foreground">Available warehouse funding</p><p className="mt-1 text-lg font-semibold text-sky-700">{finance.isLoading ? "Loading…" : finance.isError ? "Unavailable" : money(availableFunding)}</p></div>
                <div><p className="text-xs text-muted-foreground">Partner / trip balance</p><p className="mt-1 text-lg font-semibold">{money(paymentTargetBalance)}</p></div>
                <div className="col-span-2 border-t pt-2"><p className="text-xs text-muted-foreground">Maximum payable now (based on available funds)</p><p className="text-base font-semibold">{money(availableForSelectedPayment)}</p></div>
              </div>
              <label className="block text-sm">Payment amount — enter any partial amount<Input type="number" min="0.01" max={availableForSelectedPayment} step="0.01" value={amount} onChange={(event) => setAmount(event.target.value)} placeholder={availableForSelectedPayment > 0 ? "Enter any amount up to " + money(availableForSelectedPayment) : "No funds available"} /></label>
              <Button type="button" size="sm" variant="outline" onClick={() => setAmount(availableForSelectedPayment > 0 ? String(availableForSelectedPayment) : "")} disabled={availableForSelectedPayment <= 0}>Use maximum payable now</Button>
              <div className="grid grid-cols-2 gap-2 rounded-lg border border-emerald-200 bg-emerald-50/60 p-3 dark:bg-emerald-950/10">
                <div><p className="text-xs text-muted-foreground">Partner balance after this payment</p><p className="mt-1 font-semibold text-amber-700">{money(remainingPartnerBalancePreview)}</p></div>
                <div><p className="text-xs text-muted-foreground">Warehouse funds remaining</p><p className="mt-1 font-semibold text-emerald-700">{money(remainingWarehouseFundingPreview)}</p></div>
              </div>
              <div className="space-y-2">
                <p className="text-sm font-medium">Select how you paid the partner</p>
                <div className="grid grid-cols-3 gap-2">
                  <Button type="button" variant={method === "upi" ? "default" : "outline"} className="h-auto min-h-16 flex-col gap-1 whitespace-normal" onClick={() => { setMethod("upi"); setPaymentReference(""); }}>
                    <span className="text-lg">▣</span><span>UPI via Mobile</span><span className="text-[10px] font-normal opacity-80">Google Pay · PhonePe · BHIM</span>
                  </Button>
                  <Button type="button" variant={method === "bank_transfer" ? "default" : "outline"} className="h-auto min-h-16 flex-col gap-1 whitespace-normal" onClick={() => { setMethod("bank_transfer"); setPaymentReference(""); }}>
                    <span className="text-lg">▤</span><span>Bank Transfer</span><span className="text-[10px] font-normal opacity-80">NEFT · RTGS · IMPS</span>
                  </Button>
                  <Button type="button" variant={method === "cash" ? "default" : "outline"} className="h-auto min-h-16 flex-col gap-1 whitespace-normal" onClick={() => { setMethod("cash"); setPaymentReference(""); }}>
                    <span className="text-lg">₹</span><span>Cash</span><span className="text-[10px] font-normal opacity-80">Hand over & record</span>
                  </Button>
                </div>
              </div>
              {method === "upi" ? <div className="space-y-3 rounded-md border border-sky-200 bg-sky-50/60 p-3 dark:bg-sky-950/10">
                <div><p className="text-sm font-semibold">UPI via mobile — pay and record</p><p className="text-xs text-muted-foreground">Enter the partner's UPI ID. On mobile, open the UPI app using the payment link; on desktop, pay using your phone and return here to record the transaction.</p></div>
                <label className="block text-sm">Partner UPI ID<Input value={recipientUpiId} onChange={(event) => setRecipientUpiId(event.target.value)} placeholder="name@okbank / mobile@upi" /></label>
                {recipientUpiId.trim() && Number(amount) > 0 && <a className="inline-flex rounded-md border bg-background px-3 py-2 text-sm font-medium text-sky-700 underline" href={`upi://pay?pa=${encodeURIComponent(recipientUpiId.trim())}&pn=${encodeURIComponent(selectedPartner.name)}&am=${encodeURIComponent(amount)}&cu=INR&tn=${encodeURIComponent("AgriConnect farm collection settlement")}`}>Open UPI app to pay {money(Number(amount))}</a>}
                <label className="block text-sm">Successful UPI transaction ID / UTR<Input value={paymentReference} onChange={(event) => setPaymentReference(event.target.value)} placeholder="Enter UPI transaction reference after payment" /></label>
                <p className="text-xs text-muted-foreground">On a mobile device, the link can open an installed UPI app. On desktop, use your phone's UPI app and enter the UPI ID manually.</p>
              </div> : method === "bank_transfer" ? <div className="space-y-3 rounded-md border border-violet-200 bg-violet-50/60 p-3 dark:bg-violet-950/10">
                <div><p className="text-sm font-semibold">Bank transfer — mobile banking / net banking</p><p className="text-xs text-muted-foreground">Enter the partner's beneficiary details, make the transfer in your bank app or net banking, then record the bank reference.</p></div>
                <div className="grid gap-2 sm:grid-cols-2">
                  <label className="block text-sm">Account holder<Input value={recipientBank.accountHolderName} onChange={(event) => setRecipientBank({ ...recipientBank, accountHolderName: event.target.value })} placeholder="Beneficiary name" /></label>
                  <label className="block text-sm">Bank name<Input value={recipientBank.bankName} onChange={(event) => setRecipientBank({ ...recipientBank, bankName: event.target.value })} placeholder="Bank name" /></label>
                  <label className="block text-sm">Account number<Input value={recipientBank.accountNumber} onChange={(event) => setRecipientBank({ ...recipientBank, accountNumber: event.target.value })} placeholder="Beneficiary account number" /></label>
                  <label className="block text-sm">IFSC code<Input value={recipientBank.ifscCode} onChange={(event) => setRecipientBank({ ...recipientBank, ifscCode: event.target.value.toUpperCase() })} placeholder="11-character IFSC" maxLength={11} /></label>
                </div>
                <label className="block text-sm">Successful bank UTR / transaction reference<Input value={paymentReference} onChange={(event) => setPaymentReference(event.target.value)} placeholder="Enter UTR after successful transfer" /></label>
                <p className="text-xs text-muted-foreground">Enter the partner's beneficiary details, transfer using your mobile banking app or net banking, then enter the successful UTR. Only the last four account digits are stored with this payment record.</p>
              </div> : <div className="space-y-2 rounded-md border border-amber-200 bg-amber-50/60 p-3 dark:bg-amber-950/10">
                <p className="text-sm font-semibold">Cash — hand over and record</p>
                <div className="rounded-md border bg-background p-3"><p className="text-xs text-muted-foreground">Cash receipt number</p><p className="mt-1 font-semibold break-all">{lastCashReceipt?.receiptNumber || "Generated automatically after recording payment"}</p></div>
                {lastCashReceipt && <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-emerald-200 bg-emerald-50 p-3 dark:bg-emerald-950/10"><div><p className="text-sm font-semibold text-emerald-800">Cash payment recorded</p><p className="text-xs text-muted-foreground">Receipt {lastCashReceipt.receiptNumber}</p></div><Button type="button" size="sm" onClick={() => window.print()}>Print receipt</Button></div>}
                <p className="text-xs text-muted-foreground">No receipt number is required from you. After handing the cash to the delivery partner, click Record Cash Payment. AgriConnect generates the receipt reference automatically.</p>
              </div>}
              <label className="block text-sm">Payment date<Input type="date" value={paymentDate} onChange={(event) => setPaymentDate(event.target.value)} /></label>
              <label className="block text-sm">Remarks (optional)<Input value={notes} onChange={(event) => setNotes(event.target.value)} placeholder="Payment remarks" /></label>
              <Button className="w-full" onClick={() => recordPayment.mutate()} disabled={recordPayment.isPending || !paymentTargetTrips.length || !(Number(amount) > 0) || Number(amount) > paymentTargetBalance + 0.001 || (method === "upi" && (!recipientUpiId.trim() || !recipientUpiId.includes("@"))) || (method === "bank_transfer" && (!recipientBank.accountHolderName.trim() || !recipientBank.bankName.trim() || recipientBank.accountNumber.trim().length < 6 || !/^[A-Z]{4}0[A-Z0-9]{6}$/.test(recipientBank.ifscCode.trim().toUpperCase()))) || availableFunding + 0.001 < Number(amount) || selectedPartner.unknownEarnings > 0}>
                {recordPayment.isPending ? "Processing allocation…" : method === "cash" ? "Record cash payment" : method === "upi" ? "Record UPI payment" : "Record bank transfer"}
              </Button>
              {Number(amount) > availableFunding + 0.001 && <p className="text-xs text-amber-700">Entered amount exceeds available warehouse funding. Maximum payable now: {money(availableForSelectedPayment)}.</p>}
              {availableFunding <= 0 && <p className="text-xs text-amber-700">No warehouse funds are currently available. Wait for Admin funding to be received before recording a partner payment.</p>}
              {selectedPartner.unknownEarnings > 0 && <p className="text-xs text-amber-700">{selectedPartner.unknownEarnings} trip earning(s) are unavailable. Resolve them before an overall payment to avoid an incorrect allocation.</p>}
              <p className="text-xs text-muted-foreground">The page records a payment against the selected trip(s). Enter the actual cash receipt or successful UPI / bank transaction reference. A reference entered here is not itself proof of gateway settlement.</p>
            </>}
          </CardContent>
        </Card>
      </div>
    </div>
  );
}
