"use client";

import { useMemo, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { CalendarDays, RefreshCw, Truck, Wallet, Warehouse, CheckCircle2 } from "lucide-react";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../../components/ui/card";
import { Button } from "../../../components/ui/button";
import { Input } from "../../../components/ui/input";
import { WarehousePageHeader } from "../../../components/warehouse/warehouse-page-header";
import { api } from "../../../lib/api/client";
import toast from "react-hot-toast";

const inr = (value: any) => `₹${Number(value || 0).toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
const makeShiftId = () =>
  (Date.now().toString(16).slice(-8).padStart(8, "0") + Math.random().toString(16).slice(2, 18).padEnd(16, "0")).slice(0, 24);

export default function WarehouseDailyOperationsPage() {
  const queryClient = useQueryClient();
  const today = new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
  const [shiftId, setShiftId] = useState(makeShiftId);
  const [shiftDate, setShiftDate] = useState(today);
  const [deliveryPartnerId, setDeliveryPartnerId] = useState("");
  const [orderIdsText, setOrderIdsText] = useState("");
  const [partnerDailyPay, setPartnerDailyPay] = useState("1000");
  const [approvedFuelAmount, setApprovedFuelAmount] = useState("0");
  const [farmCollectionTransportAmount, setFarmCollectionTransportAmount] = useState("0");
  const [otherApprovedTransportCosts, setOtherApprovedTransportCosts] = useState("0");
  const [notes, setNotes] = useState("");
  const [busy, setBusy] = useState(false);
  const [settlingId, setSettlingId] = useState("");
  const [partnerReference, setPartnerReference] = useState("");
  const [farmReference, setFarmReference] = useState("");

  const partnersQuery = useQuery({
    queryKey: ["hubDailyAvailableDeliveryPartners"],
    queryFn: () => api.get("/delivery/partners/available"),
    refetchInterval: 30000,
  });
  const operationsQuery = useQuery({
    queryKey: ["hubDailyOperations"],
    queryFn: () => api.get("/settlements/warehouse/daily-operations"),
    refetchInterval: 30000,
  });
  const partners = partnersQuery.data?.data?.data ?? partnersQuery.data?.data ?? [];
  const operations = operationsQuery.data?.data?.data ?? operationsQuery.data?.data ?? [];
  const selectedPartner = useMemo(() => partners.find((item: any) => String(item.id) === deliveryPartnerId), [partners, deliveryPartnerId]);

  const createOperation = async (event: React.FormEvent) => {
    event.preventDefault();
    const orderIds = orderIdsText.split(/[\\s,;]+/).map((value) => value.trim()).filter(Boolean);
    if (!deliveryPartnerId || orderIds.length === 0) {
      toast.error("Select a delivery partner and enter completed order IDs.");
      return;
    }
    setBusy(true);
    try {
      const response = await api.post("/settlements/warehouse/daily-operations", {
        shiftId,
        shiftDate,
        deliveryPartnerId,
        orderIds,
        partnerDailyPay: Number(partnerDailyPay),
        approvedFuelAmount: Number(approvedFuelAmount),
        farmCollectionTransportAmount: Number(farmCollectionTransportAmount),
        otherApprovedTransportCosts: Number(otherApprovedTransportCosts),
        notes,
      });
      const result = response?.data?.data ?? response?.data ?? {};
      toast.success(`Daily shift recorded. Transport shortfall: ${inr(result.transportShortfall)}`);
      setOrderIdsText("");
      setNotes("");
      setShiftId(makeShiftId());
      await queryClient.invalidateQueries({ queryKey: ["hubDailyOperations"] });
    } catch (error: any) {
      toast.error(error?.response?.data?.detail || error?.message || "Could not record the daily shift.");
    } finally {
      setBusy(false);
    }
  };

  const settleOperation = async (operationId: string) => {
    if (!partnerReference.trim()) {
      toast.error("Enter the partner payment UTR / reference.");
      return;
    }
    setSettlingId(operationId);
    try {
      await api.put(`/settlements/warehouse/daily-operations/${operationId}/settle`, {
        partnerPayoutReference: partnerReference.trim(),
        farmCollectionPayoutReference: farmReference.trim(),
      });
      toast.success("Daily partner and farm collection payments recorded.");
      setPartnerReference("");
      setFarmReference("");
      await queryClient.invalidateQueries({ queryKey: ["hubDailyOperations"] });
    } catch (error: any) {
      toast.error(error?.response?.data?.detail || error?.message || "Could not record the payout.");
    } finally {
      setSettlingId("");
    }
  };

  return (
    <div className="mx-auto w-full max-w-[1600px] space-y-5 pb-8">
      <WarehousePageHeader
        eyebrow="Local Hub finance"
        title="Daily Delivery Operations"
        description="Record completed delivery shifts, partner daily pay, approved fuel, farm collection transport and the remaining maintenance reserve."
        actions={<Button variant="outline" size="sm" onClick={() => { void operationsQuery.refetch(); void partnersQuery.refetch(); }}><RefreshCw className="mr-2 h-4 w-4" /> Refresh</Button>}
      />

      <div className="grid gap-4 md:grid-cols-3">
        <Card><CardContent className="p-4"><p className="text-sm text-muted-foreground">Default daily partner payment</p><p className="mt-1 text-2xl font-bold">{inr(1000)}</p><p className="text-xs text-muted-foreground">Editable per shift before submission</p></CardContent></Card>
        <Card><CardContent className="p-4"><p className="text-sm text-muted-foreground">Recorded shifts</p><p className="mt-1 text-2xl font-bold">{operations.length}</p><p className="text-xs text-muted-foreground">Local Hub daily records</p></CardContent></Card>
        <Card><CardContent className="p-4"><p className="text-sm text-muted-foreground">Awaiting partner payout</p><p className="mt-1 text-2xl font-bold">{operations.filter((item: any) => item.partnerPayoutStatus !== "paid").length}</p><p className="text-xs text-muted-foreground">Payment reference still required</p></CardContent></Card>
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2"><Truck className="h-5 w-5" /> Record completed delivery shift</CardTitle>
          <CardDescription>Only paid orders already assigned to this delivery partner can be included. The backend calculates the transport pool from their saved order records.</CardDescription>
        </CardHeader>
        <CardContent>
          <form className="grid gap-4 md:grid-cols-2" onSubmit={createOperation}>
            <div><label className="mb-1 block text-sm font-medium">Shift date</label><Input type="date" value={shiftDate} onChange={(event) => setShiftDate(event.target.value)} required /></div>
            <div><label className="mb-1 block text-sm font-medium">Delivery partner</label><select className="h-10 w-full rounded-md border bg-background px-3 text-sm" value={deliveryPartnerId} onChange={(event) => setDeliveryPartnerId(event.target.value)} required><option value="">Select available partner</option>{partners.map((partner: any) => <option key={partner.id} value={partner.id}>{partner.name} · {partner.vehicleType || "Vehicle"} · {partner.phone || "No phone"}</option>)}</select></div>
            <div className="md:col-span-2"><label className="mb-1 block text-sm font-medium">Completed order IDs</label><textarea className="min-h-24 w-full rounded-md border bg-background p-3 text-sm" value={orderIdsText} onChange={(event) => setOrderIdsText(event.target.value)} placeholder="Paste order Mongo IDs separated by commas or new lines" required /><p className="mt-1 text-xs text-muted-foreground">Orders must already be paid and assigned to the selected partner. Do not enter customer-facing order numbers.</p></div>
            <div><label className="mb-1 block text-sm font-medium">Partner daily payment (₹)</label><Input type="number" min="0" max="10000" step="0.01" value={partnerDailyPay} onChange={(event) => setPartnerDailyPay(event.target.value)} required /></div>
            <div><label className="mb-1 block text-sm font-medium">Approved fuel reimbursement (₹)</label><Input type="number" min="0" max="10000" step="0.01" value={approvedFuelAmount} onChange={(event) => setApprovedFuelAmount(event.target.value)} required /></div>
            <div><label className="mb-1 block text-sm font-medium">Farm collection transport (₹)</label><Input type="number" min="0" max="100000" step="0.01" value={farmCollectionTransportAmount} onChange={(event) => setFarmCollectionTransportAmount(event.target.value)} required /></div>
            <div><label className="mb-1 block text-sm font-medium">Other approved transport costs (₹)</label><Input type="number" min="0" max="100000" step="0.01" value={otherApprovedTransportCosts} onChange={(event) => setOtherApprovedTransportCosts(event.target.value)} required /></div>
            <div className="md:col-span-2"><label className="mb-1 block text-sm font-medium">Notes</label><Input value={notes} onChange={(event) => setNotes(event.target.value)} placeholder="Optional shift notes / collection manifest reference" /></div>
            {selectedPartner && <div className="md:col-span-2 rounded-lg bg-muted/50 p-3 text-sm"><p className="font-medium">{selectedPartner.name}</p><p className="text-muted-foreground">{selectedPartner.vehicleNumber || selectedPartner.vehicleType || "Delivery vehicle"} · {selectedPartner.phone || ""}</p></div>}
            <div className="md:col-span-2 flex justify-end"><Button type="submit" disabled={busy}>{busy ? "Saving shift..." : "Record daily operation"}</Button></div>
          </form>
        </CardContent>
      </Card>

      <Card>
        <CardHeader><CardTitle className="flex items-center gap-2"><Wallet className="h-5 w-5" /> Daily settlement records</CardTitle><CardDescription>Transport funding, partner payment, collection transport and the balance available for platform / warehouse maintenance.</CardDescription></CardHeader>
        <CardContent className="space-y-3">
          {operations.length === 0 ? <p className="py-8 text-center text-sm text-muted-foreground">No daily hub operations recorded yet.</p> : operations.map((item: any) => (
            <div key={item.id} className="rounded-lg border p-4 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2"><div><p className="font-semibold">{item.shiftDate} · {item.orderCount} orders</p><p className="text-xs text-muted-foreground">Shift {item.shiftId} · {item.deliveryPartnerId}</p></div><span className={item.partnerPayoutStatus === "paid" ? "rounded-full bg-emerald-500/10 px-2 py-1 text-xs text-emerald-700" : "rounded-full bg-amber-500/10 px-2 py-1 text-xs text-amber-700"}>{item.partnerPayoutStatus || "pending"}</span></div>
              <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4 text-sm">
                <div><p className="text-muted-foreground">Transport pool</p><p className="font-semibold">{inr(item.transportFundingPool)}</p></div>
                <div><p className="text-muted-foreground">Partner daily pay</p><p className="font-semibold">{inr(item.partnerDailyPay)}</p></div>
                <div><p className="text-muted-foreground">Fuel + collection</p><p className="font-semibold">{inr(Number(item.approvedFuelAmount || 0) + Number(item.farmCollectionTransportAmount || 0))}</p></div>
                <div><p className="text-muted-foreground">Maintenance reserve</p><p className="font-semibold">{inr(item.platformMaintenanceReserve)}</p></div>
              </div>
              {Number(item.transportShortfall || 0) > 0 && <p className="rounded-md bg-amber-500/10 p-2 text-sm text-amber-800">Transport funding shortfall: {inr(item.transportShortfall)}. This shift needs Admin review.</p>}
              {item.partnerPayoutStatus !== "paid" && <div className="grid gap-2 md:grid-cols-3"><Input value={settlingId === item.id ? partnerReference : ""} onChange={(event) => setPartnerReference(event.target.value)} placeholder="Partner UTR / payment reference" /><Input value={settlingId === item.id ? farmReference : ""} onChange={(event) => setFarmReference(event.target.value)} placeholder="Farm transporter reference (if applicable)" /><Button disabled={settlingId === item.id} onClick={() => void settleOperation(item.id)}>{settlingId === item.id ? "Saving..." : "Record payments"}</Button></div>}
              {item.partnerPayoutReference && <p className="text-xs text-muted-foreground">Partner payment reference: {item.partnerPayoutReference}</p>}
            </div>
          ))}
        </CardContent>
      </Card>
    </div>
  );
}
