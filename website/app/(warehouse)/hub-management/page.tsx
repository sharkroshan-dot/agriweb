"use client";

import { useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSession } from "next-auth/react";
import { api } from "../../lib/api/client";
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from "../../components/ui/card";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Badge } from "../../components/ui/badge";
import { Warehouse, PackageCheck, Truck, Plus, RefreshCw, Copy, CheckCircle2, ArrowRight, Clock3, MapPin, ClipboardCheck, Wallet, Check, XCircle, Users, UserCheck, UserX, BarChart3, ShieldCheck, CalendarDays, Building2 } from "lucide-react";
import toast from "react-hot-toast";
import { DeliveryPartnerManagementPage } from "../warehouse/delivery-partners/page";
import { Map as DeliveryMap } from "../../components/shared/map";
import { FacilityCodCollectionPage } from "../warehouse/cod-collection/page";

const unwrap = (value: any) => value?.data?.data ?? value?.data ?? value ?? {};
const readableStatus = (value: string) => String(value || "pending").replaceAll("_", " ").replace(/\b\w/g, (c) => c.toUpperCase());
const displayLocation = (value: any): string => {
  if (!value) return "";
  if (typeof value === "string" || typeof value === "number") return String(value).trim();
  if (Array.isArray(value)) return value.map(displayLocation).filter(Boolean).join(", ");
  if (typeof value === "object") {
    const parts = [
      value.addressLine1, value.addressLine2, value.address, value.street,
      value.locality, value.village, value.town, value.city, value.area,
      value.taluk, value.subDistrict, value.tehsil, value.district,
      value.state, value.pincode, value.postalCode, value.zipCode,
    ].map(displayLocation).filter(Boolean);
    return [...new Set(parts)].join(", ");
  }
  return "";
};
const orderDeliveryAddress = (order: any): string => {
  const address = order.deliveryAddress || order.shippingAddress || order.customerAddress || order.delivery_address || order.address || order.customer?.address || order.user?.address || {};
  const formatted = displayLocation(address);
  const scalarAddress = [
    order.deliveryAddressLine1, order.deliveryAddressLine2, order.deliveryLocality,
    order.deliveryArea, order.deliveryVillage, order.deliveryTown, order.deliveryCity,
    order.deliveryTaluk, order.deliveryDistrict, order.deliveryState, order.deliveryPincode,
  ].filter((value) => typeof value === "string" && value.trim()).join(", ");
  return formatted || scalarAddress;
};
const orderCoordinates = (order: any): { lat: number; lng: number } | null => {
  // Only accept coordinates that explicitly belong to the customer delivery
  // destination. Generic order.location may refer to a warehouse, hub, or
  // collection point and must never be plotted as a customer stop.
  const candidates = [
    order.customerDeliveryLocation,
    order.customerLocation,
    order.deliveryLocation,
    order.deliveryCoordinates,
    order.deliveryAddress?.location,
    order.deliveryAddress?.coordinates,
    order.shippingAddress?.location,
    order.shippingAddress?.coordinates,
    order.customerAddress?.location,
    order.customerAddress?.coordinates,
    order.delivery_address?.location,
    order.delivery_address?.coordinates,
  ];
  for (const candidate of candidates) {
    const coords = candidate?.coordinates || candidate;
    if (Array.isArray(coords) && coords.length >= 2) {
      const lng = Number(coords[0]); const lat = Number(coords[1]);
      if (Number.isFinite(lat) && Number.isFinite(lng) && Math.abs(lat) <= 90 && Math.abs(lng) <= 180) return { lat, lng };
    }
    const lat = Number(candidate?.lat ?? candidate?.latitude);
    const lng = Number(candidate?.lng ?? candidate?.lon ?? candidate?.longitude);
    if (Number.isFinite(lat) && Number.isFinite(lng) && Math.abs(lat) <= 90 && Math.abs(lng) <= 180) return { lat, lng };
  }
  return null;
};
const orderRouteArea = (order: any): string => {
  const address = order.deliveryAddress || order.shippingAddress || order.customerAddress || order.address || {};
  const area = [address.locality, address.area, address.village, address.town, address.city, address.taluk, address.district, order.deliveryArea, order.deliveryCity, order.deliveryDistrict].find((value) => typeof value === "string" && value.trim());
  return String(area || orderDeliveryAddress(order).split(",")[0] || "Address not specified").trim().toLowerCase();
};


export default function LocalHubManagementPage() {
  const { data: session } = useSession();
  const searchParams = useSearchParams();
  const requestedView = searchParams.get("view") || "dashboard";
  const activeView = requestedView === "cod-handover" ? "cash-collection" : requestedView;
  const isIncomingView = activeView === "incoming";
  const isCashCollectionView = activeView === "cash-collection";
  const isDailySettlementView = activeView === "partner-settlements";
  const isDeliveryOperationsView = activeView === "delivery";

  const isDeliveryPartnersView = activeView === "delivery-partners";
  const isReportsView = activeView === "reports";
  const isHubManager = (session?.user as any)?.facilityType === "local_hub";
  const qc = useQueryClient();
  const [form, setForm] = useState({ name: "", district: "", state: "Tamil Nadu", address: "", capacity: "5000", managerName: "", username: "", email: "", serviceAreas: "", pickupRadiusKm: "15" });
  const [coverageDrafts, setCoverageDrafts] = useState<Record<string, { serviceAreas: string; pickupRadiusKm: string }>>({});
  const [createdCredentials, setCreatedCredentials] = useState<any>(null);
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [hubPartnerSearch, setHubPartnerSearch] = useState("");
  const [partnerByOrderId, setPartnerByOrderId] = useState<Record<string, string>>({});
  const [selectedDeliveryRouteId, setSelectedDeliveryRouteId] = useState("");
  const [selectedDeliveryPartnerId, setSelectedDeliveryPartnerId] = useState("");
  const [selectedReceipt, setSelectedReceipt] = useState<any>(null);
  const [receiptItems, setReceiptItems] = useState<any[]>([]);
  const [receiptQualityApproved, setReceiptQualityApproved] = useState(false);
  const [receiptNotes, setReceiptNotes] = useState("");
  const [incomingSearch, setIncomingSearch] = useState("");
  const [incomingTab, setIncomingTab] = useState("pending");
  const [incomingDateRange, setIncomingDateRange] = useState("today");
  const [selectedIncomingTransferId, setSelectedIncomingTransferId] = useState<string | null>(null);
  const [selectedIncomingTransferIds, setSelectedIncomingTransferIds] = useState<string[]>([]);
  const [settlementDate, setSettlementDate] = useState(() => { const now = new Date(); return new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 10); });
  const [settlementPaymentMethod, setSettlementPaymentMethod] = useState<Record<string, string>>({});
  const [settlementReferences, setSettlementReferences] = useState<Record<string, string>>({});
  const [settlementUpiIds, setSettlementUpiIds] = useState<Record<string, string>>({});
  const [settlementTab, setSettlementTab] = useState<"pending" | "paid" | "all">("pending");
  const [settlementSearch, setSettlementSearch] = useState("");
  const [selectedSettlementPartnerId, setSelectedSettlementPartnerId] = useState("");
  const [settlementRemarks, setSettlementRemarks] = useState<Record<string, string>>({});
  const [settlementPartnerFilter, setSettlementPartnerFilter] = useState("all");
  const [settlementStatusFilter, setSettlementStatusFilter] = useState("all");
  const [selectedSettlementIds, setSelectedSettlementIds] = useState<string[]>([]);
  const [fundRequestDescription, setFundRequestDescription] = useState("");
  const [hubBankDraft, setHubBankDraft] = useState({ accountHolderName: "", bankName: "", accountNumber: "", ifscCode: "" });
  const [confirmHubBankNumber, setConfirmHubBankNumber] = useState("");

  const openReceiptForm = (order: any) => {
    setSelectedReceipt(order);
    setReceiptItems((order.items || []).map((item: any, index: number) => {
      const expected = Number(item.expectedQuantity ?? item.quantity ?? item.allocatedQuantity ?? item.packedQuantity ?? 0);
      return {
        itemId: String(item.itemId || item._id || item.id || index),
        productId: item.productId || item.product_id,
        expectedQuantity: expected,
        productName: item.productName || item.name || item.product?.name || "Produce",
        unit: item.unit || item.measurementUnit || "kg",
        receivedQuantity: String(expected),
        damagedQuantity: "0",
        rejectedQuantity: "0",
        notes: "",
      };
    }));
    setReceiptQualityApproved(false);
    setReceiptNotes("");
  };
  const hubPartnersQuery = useQuery({
    queryKey: ["hubDeliveryPartners"],
    queryFn: async () => unwrap(await api.get("/hub/me/delivery-partners")),
    enabled: Boolean(session?.user && isHubManager && (isDeliveryOperationsView || isDeliveryPartnersView)),
    refetchInterval: 15000,
    retry: 1,
  });
  const dailySettlementsQuery = useQuery({ queryKey: ["hubDailySettlements", settlementDate], queryFn: async () => unwrap(await api.get("/hub/me/daily-settlements", { params: { date: settlementDate } })), enabled: Boolean(session?.user && isHubManager && isDailySettlementView), refetchInterval: 15000, retry: 1 });
  const hubFundRequestsQuery = useQuery({ queryKey: ["hubFundRequests"], queryFn: async () => unwrap(await api.get("/hub/me/fund-requests")), enabled: Boolean(session?.user && isHubManager && isDailySettlementView), refetchInterval: 20000, retry: 1 });
  const hubBankAccountQuery = useQuery({ queryKey: ["hubPayoutBankAccount"], queryFn: async () => unwrap(await api.get("/hub/me/bank-account")), enabled: Boolean(session?.user && isHubManager && isDailySettlementView), retry: 1 });
  const savedHubBank = hubBankAccountQuery.data?.bankAccount || null;
  const saveHubBankAccount = useMutation({ mutationFn: () => api.put("/hub/me/bank-account", { ...hubBankDraft, accountHolderName: hubBankDraft.accountHolderName.trim(), bankName: hubBankDraft.bankName.trim(), accountNumber: hubBankDraft.accountNumber.trim(), ifscCode: hubBankDraft.ifscCode.trim().toUpperCase() }), onSuccess: () => { toast.success("Local Hub bank account saved. Confirm the account number to continue."); setHubBankDraft({ accountHolderName: "", bankName: "", accountNumber: "", ifscCode: "" }); setConfirmHubBankNumber(""); qc.invalidateQueries({ queryKey: ["hubPayoutBankAccount"] }); }, onError: (error:any) => toast.error(error?.response?.data?.detail || "Could not save Local Hub bank account") });
  const confirmHubBankAccount = useMutation({ mutationFn: () => api.post("/hub/me/bank-account/confirm", { accountNumber: confirmHubBankNumber.trim() }), onSuccess: () => { toast.success("Local Hub bank account confirmed"); setConfirmHubBankNumber(""); qc.invalidateQueries({ queryKey: ["hubPayoutBankAccount"] }); }, onError: (error:any) => toast.error(error?.response?.data?.detail || "Could not confirm Local Hub bank account") });
  const createHubFundRequest = useMutation({ mutationFn: (payload: { workDate: string; partnerIds: string[]; notes?: string }) => api.post("/hub/me/fund-requests", payload), onSuccess: () => { toast.success("Funding request submitted to your parent warehouse"); setSelectedSettlementIds([]); qc.invalidateQueries({ queryKey: ["hubFundRequests"] }); qc.invalidateQueries({ queryKey: ["hubDailySettlements"] }); }, onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not submit funding request") });
  const [settlementHistoryOpen, setSettlementHistoryOpen] = useState(false);
  const settlementHistoryQuery = useQuery({ queryKey: ["hubDailySettlementHistory"], queryFn: async () => unwrap(await api.get("/hub/me/daily-settlements/history", { params: { limit: 200 } })), enabled: Boolean(session?.user && isHubManager && isDailySettlementView && settlementHistoryOpen), staleTime: 15000, retry: 1 });
  const payDailySettlement = useMutation({ mutationFn: ({ partnerId, method, reference, notes }: { partnerId: string; method: string; reference: string; notes?: string }) => api.post(`/hub/me/daily-settlements/${partnerId}/pay`, { paymentMethod: method, reference: reference || undefined, notes: notes || undefined }, { params: { date: settlementDate } }), onSuccess: () => { toast.success("₹1,000 daily partner payment recorded"); qc.invalidateQueries({ queryKey: ["hubDailySettlements"] }); }, onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not record daily payment") });
  const hubReportsQuery = useQuery({
    queryKey: ["hubOperationalReports"],
    queryFn: async () => unwrap(await api.get("/hub/me/reports")),
    enabled: Boolean(session?.user && isHubManager && isReportsView),
    refetchInterval: 30000,
    retry: 1,
  });
  const reviewHubPartner = useMutation({
    mutationFn: ({ applicationId, decision }: { applicationId: string; decision: "approve" | "reject" }) =>
      api.put("/hub/me/delivery-partners/applications/" + applicationId, undefined, { params: { decision } }),
    onSuccess: (response: any) => {
      toast.success(unwrap(response).message || "Partner application updated");
      qc.invalidateQueries({ queryKey: ["hubDeliveryPartners"] });
    },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not review partner application"),
  });
  const removeHubPartner = useMutation({
    mutationFn: (partnerId: string) => api.delete("/hub/me/delivery-partners/" + partnerId),
    onSuccess: (response: any) => {
      toast.success(unwrap(response).message || "Delivery partner removed");
      qc.invalidateQueries({ queryKey: ["hubDeliveryPartners"] });
    },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not remove delivery partner"),
  });
  const assignHubPartner = useMutation({
    mutationFn: ({ orderId, partnerId }: { orderId: string; partnerId: string }) =>
      api.post("/hub/me/orders/" + orderId + "/assign-partner", { deliveryPartnerId: partnerId }),
    onSuccess: (response: any) => {
      toast.success(unwrap(response).message || "Order assigned to delivery partner");
      qc.invalidateQueries({ queryKey: ["warehouse-local-hubs"] });
    },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not assign delivery partner"),
  });
  const hubsQuery = useQuery({
    queryKey: ["warehouse-local-hubs"],
    queryFn: async () => unwrap(await api.get(isHubManager ? "/hub/me/dashboard" : "/warehouse/me/local-hubs")),
    enabled: Boolean(session?.user),
    refetchInterval: 30000,
    retry: 1,
  });
  const createHub = useMutation({
    mutationFn: async () => unwrap(await api.post("/warehouse/me/local-hubs", { ...form, capacity: Number(form.capacity), serviceAreas: form.serviceAreas.split(/[,;]+|\r?\n/).map((value) => value.trim()).filter(Boolean), pickupRadiusKm: Number(form.pickupRadiusKm) })),
    onSuccess: (result) => {
      setCreatedCredentials(result);
      setForm({ name: "", district: "", state: "Tamil Nadu", address: "", capacity: "5000", managerName: "", username: "", email: "", serviceAreas: "", pickupRadiusKm: "15" });
      qc.invalidateQueries({ queryKey: ["warehouse-local-hubs"] });
      toast.success(result?.data?.emailSent ? "Local hub created; login credentials emailed to the manager" : "Local hub created, but credential email failed. Copy the temporary password below.");
    },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not create local hub"),
  });
  const updateCoverage = useMutation({
    mutationFn: ({ id, value }: { id: string; value: { serviceAreas: string[]; pickupRadiusKm: number } }) => api.patch(`/warehouse/me/local-hubs/${id}/coverage`, value),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["warehouse-local-hubs"] }); qc.invalidateQueries({ queryKey: ["warehousePickupAreaDirectory"] }); toast.success("Local Hub pickup coverage saved"); },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not update Local Hub coverage"),
  });
  const resendLogin = useMutation({
    mutationFn: (id: string) => api.post(`/warehouse/me/local-hubs/${id}/resend-login`, {}),
    onSuccess: (response: any) => {
      const data = unwrap(response);
      toast.success(data?.message || "New temporary login details emailed to the manager");
      qc.invalidateQueries({ queryKey: ["warehouse-local-hubs"] });
    },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not email login details. Check backend SMTP settings."),
  });
  const bulkReceiveSelected = useMutation({
    mutationFn: async (transfersToReceive: any[]) => {
      const succeeded: string[] = [];
      const failed: string[] = [];
      for (const transfer of transfersToReceive) {
        try {
          const items = (transfer.items || []).map((item: any, index: number) => ({
            itemId: String(item.itemId || item._id || item.id || index),
            productId: item.productId || item.product_id || undefined,
            receivedQuantity: Number(item.expectedQuantity ?? item.quantity ?? item.allocatedQuantity ?? item.packedQuantity ?? 0),
            damagedQuantity: 0,
            rejectedQuantity: 0,
          }));
          if (!items.length || items.some((item: any) => !Number.isFinite(item.receivedQuantity) || item.receivedQuantity < 0)) {
            throw new Error("Packed item quantities unavailable; verify this transfer individually.");
          }
          await api.post(`/hub/me/transfers/${transfer.transferId}/receive`, {
            items,
            qualityApproved: true,
            notes: "Bulk receipt confirmation: operator confirmed packed quantities and quality after physical inspection.",
          });
          succeeded.push(transfer.orderNumber || transfer.transferNumber || transfer.transferId);
        } catch (error: any) {
          failed.push(`${transfer.orderNumber || transfer.transferNumber || transfer.transferId}: ${error?.response?.data?.detail || error?.message || "receipt failed"}`);
        }
      }
      return { succeeded, failed };
    },
    onSuccess: (result: any) => {
      setSelectedIncomingTransferIds([]);
      setSelectedIncomingTransferId(null);
      qc.invalidateQueries({ queryKey: ["warehouse-local-hubs"] });
      if (result.failed.length) toast.error(`Received ${result.succeeded.length}; failed ${result.failed.length}. ${result.failed.join(" | ")}`);
      else toast.success(`Successfully verified and received ${result.succeeded.length} selected transfer(s)`);
    },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not process selected receipts"),
  });
  const receive = useMutation({
    mutationFn: () => api.post(`/hub/me/transfers/${selectedReceipt.transferId}/receive`, {
      items: receiptItems.map((item) => ({
        itemId: item.itemId,
        productId: item.productId || undefined,
        receivedQuantity: Number(item.receivedQuantity),
        damagedQuantity: Number(item.damagedQuantity),
        rejectedQuantity: Number(item.rejectedQuantity),
        notes: item.notes || undefined,
      })),
      qualityApproved: receiptQualityApproved,
      notes: receiptNotes || undefined,
    }),
    onSuccess: (response: any) => {
      const data = unwrap(response);
      setSelectedReceipt(null);
      qc.invalidateQueries({ queryKey: ["warehouse-local-hubs"] });
      if (data.receiptStatus === "approved") toast.success(data.message || "Receipt quantities and quality verified");
      else toast.error(data.message || "Receipt discrepancy recorded. Resolve it before publishing.");
    },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not save receipt verification"),
  });
  const changePassword = useMutation({ mutationFn: () => api.post("/hub/me/change-password", { currentPassword, newPassword }), onSuccess: () => { setCurrentPassword(""); setNewPassword(""); qc.invalidateQueries({ queryKey: ["warehouse-local-hubs"] }); toast.success("Password changed successfully"); }, onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not change password") });
  const bulkProcess = useMutation({
    mutationFn: async () => {
      // Bulk action is deliberately limited to already verified receipts.
      // Physical quantity and quality confirmation must be completed per shipment.
      const refreshed: any = unwrap(await api.get("/hub/me/dashboard"));
      const refreshedOrders = refreshed.orders || refreshed.data?.orders || [];
      const publishable = refreshedOrders.filter((order: any) =>
        ["received", "ready_for_delivery"].includes(String(order.status || "").toLowerCase()) &&
        order.receiptStatus === "approved" &&
        !order.published
      );
      const failed: string[] = [];
      let publishedCount = 0;
      for (const order of publishable) {
        try {
          await api.post(`/hub/me/orders/${order.orderId}/publish`, {});
          publishedCount += 1;
        } catch (error: any) {
          failed.push(`${order.orderNumber || order.orderId}: ${error?.response?.data?.detail || error?.message || "publish failed"}`);
        }
      }
      return { publishedCount, failed };
    },
    onSuccess: (result: any) => {
      qc.invalidateQueries({ queryKey: ["warehouse-local-hubs"] });
      if (result.failed.length) toast.error(`Published with ${result.failed.length} issue(s). Check the affected orders and retry.`);
      else toast.success(`Published ${result.publishedCount} verified order(s) for final delivery.`);
    },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not publish verified orders"),
  });
  const dispatchDeliveryRoute = useMutation({
    mutationFn: async ({ routeOrders, partnerId }: { routeOrders: any[]; partnerId: string }) => {
      const completed: string[] = [];
      const failed: string[] = [];
      for (const order of routeOrders) {
        const orderId = String(order.orderId || order._id || "");
        if (!orderId) continue;
        try {
          if (!order.published) await api.post(`/hub/me/orders/${orderId}/publish`, {});
          await api.post(`/hub/me/orders/${orderId}/assign-partner`, { deliveryPartnerId: partnerId });
          completed.push(order.orderNumber || orderId);
        } catch (error: any) {
          failed.push(`${order.orderNumber || orderId}: ${error?.response?.data?.detail || error?.message || "dispatch failed"}`);
        }
      }
      return { completed, failed };
    },
    onSuccess: (result: any) => {
      qc.invalidateQueries({ queryKey: ["warehouse-local-hubs"] });
      if (result.failed.length) toast.error(`Assigned ${result.completed.length}; ${result.failed.length} failed. Check affected orders.`);
      else toast.success(`Assigned and dispatched ${result.completed.length} order(s) to the selected delivery partner.`);
    },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not dispatch route"),
  });
  const publish = useMutation({
    mutationFn: (id: string) => api.post(`/hub/me/orders/${id}/publish`, {}),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["warehouse-local-hubs"] }); toast.success("Order published to delivery partners"); },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not publish order"),
  });
  const result = hubsQuery.data || {};
  const hubs = result.hubs || result.data?.hubs || [];
  const orders = result.orders || result.data?.orders || [];
  const hub = result.hub || result.data?.hub || {};
  const credentialData = createdCredentials?.data || createdCredentials;
  const hubPartnerData = hubPartnersQuery.data || {};
  const hubApplications: any[] = hubPartnerData.applications || [];
  const hubMembers: any[] = hubPartnerData.members || hubApplications.filter((partner: any) => partner.status === "approved");
  // Local Hub managers may manually assign any active partner who is an approved member of this hub. KYC-pending partners remain visible; KYC state is shown as a label and does not hide the partner from the assignment list.\n  const approvedHubMembers = hubMembers.filter((partner: any) => partner.status === "approved" && partner.isActive !== false && partner.deletedAt == null);
  const filteredHubApplications = hubApplications.filter((partner: any) =>
    [partner.name, partner.phone, partner.email, partner.vehicleNumber, partner.status].join(" ").toLowerCase().includes(hubPartnerSearch.toLowerCase())
  );
  const reportSummary = hubReportsQuery.data?.summary || {};
  const canCreate = Boolean(form.name.trim() && form.district.trim() && form.state.trim() && form.address.trim() && Number(form.capacity) > 0 && form.managerName.trim() && form.username.trim() && form.email.trim());

  return <div className="warehouse-hub-management-page w-full max-w-none space-y-6">
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div><p className="text-sm font-medium text-emerald-700">Local Hub Operations</p><h1 className="mt-1 text-2xl font-bold tracking-tight">{isHubManager ? (isCashCollectionView ? "Cash Collection" : isDailySettlementView ? "Partner Settlements" : isIncomingView ? "Incoming Orders & Receiving" : isDeliveryOperationsView ? "Delivery Operations" : isDeliveryPartnersView ? "Delivery Partner Management" : isReportsView ? "Local Hub Reports" : (hub.name || "Local Hub Dashboard")) : "Local Hub Management"}</h1><p className="mt-2 max-w-3xl text-sm text-muted-foreground">{isHubManager ? (isCashCollectionView ? "Receive and reconcile cash collected by delivery partners assigned to this Local Hub." : isDailySettlementView ? "Settle daily payments for delivery partners. Any partner with at least one delivery assignment for the day is eligible for ₹1,000 (delivery count does not affect payment)." : isIncomingView ? "Verify the received quantity and quality before confirming a shipment. Only verified receipts can move to final delivery." : isDeliveryOperationsView ? "Classify physically received orders, assign local delivery partners and monitor every delivery status." : isDeliveryPartnersView ? "Review applications and manage delivery partners owned by this Local Hub." : isReportsView ? "Review this Local Hub’s receiving, delivery and cash collection performance." : "Monitor your hub activity and incoming shipment totals.") : "Create a local hub and provision its manager account. Hub managers use the same warehouse role but are restricted to their assigned hub."}</p></div>
      {isDailySettlementView ? <div className="flex items-center gap-2 rounded-xl border bg-card px-3 py-2"><CalendarDays className="h-4 w-4 text-muted-foreground" /><span className="text-xs text-muted-foreground">Work date</span><Input aria-label="Settlement work date" type="date" value={settlementDate} onChange={(event) => setSettlementDate(event.target.value)} className="w-[155px] border-0 shadow-none" /></div> : !isCashCollectionView && <Button variant="outline" onClick={() => { hubsQuery.refetch(); }} disabled={hubsQuery.isFetching}><RefreshCw className="mr-2 h-4 w-4" />Refresh</Button>}
    </div>

    {isHubManager ? <>
      {result.mustChangePassword && <Card className="rounded-xl border-amber-300"><CardHeader><CardTitle>Change temporary password</CardTitle><CardDescription>Set a new password before processing shipments.</CardDescription></CardHeader><CardContent><form className="grid gap-4 sm:grid-cols-2" onSubmit={(event) => { event.preventDefault(); changePassword.mutate(); }}><div className="space-y-1.5"><label className="text-sm font-medium">Temporary password</label><Input type="password" value={currentPassword} onChange={(e) => setCurrentPassword(e.target.value)} required minLength={8} /></div><div className="space-y-1.5"><label className="text-sm font-medium">New password</label><Input type="password" value={newPassword} onChange={(e) => setNewPassword(e.target.value)} required minLength={8} /></div><div className="sm:col-span-2"><Button type="submit" disabled={changePassword.isPending || currentPassword.length < 8 || newPassword.length < 8}>{changePassword.isPending ? "Updating…" : "Save new password"}</Button></div></form></CardContent></Card>}
      {!result.mustChangePassword && isCashCollectionView && <FacilityCodCollectionPage />}
      {!result.mustChangePassword && isDailySettlementView && <section className="space-y-4">
        {dailySettlementsQuery.isLoading ? <Card><CardContent className="p-8 text-center text-sm text-muted-foreground">Loading partner settlements…</CardContent></Card> : dailySettlementsQuery.isError ? <Card><CardContent className="p-6 text-sm text-rose-700">Could not load settlements. Refresh and verify the Local Hub API.</CardContent></Card> : (() => {
          const data = dailySettlementsQuery.data || {};
          const partners: any[] = data.partners || [];
          const assigned = partners.filter((p: any) => p.assignedToday);
          const payable = assigned.filter((p: any) => p.paymentStatus !== "paid");
          const fundingPartners = payable.filter((p: any) => p.fundingStatus !== "allocated");
          const fundingRequestAmount = fundingPartners.length * 1000;
          const paid = partners.filter((p: any) => p.paymentStatus === "paid");
          const totalPayable = payable.reduce((sum: number, p: any) => sum + Number(p.eligibleAmount || 0), 0);
          const paidTotal = paid.reduce((sum: number, p: any) => sum + Number(p.settlement?.amount || 1000), 0);
          const filtered = partners.filter((p: any) => [p.name, p.partnerCode, p.phone, p.deliveryPartnerId].join(" ").toLowerCase().includes(settlementSearch.toLowerCase()))
            .filter((p: any) => settlementPartnerFilter === "all" || (settlementPartnerFilter === "assigned" ? p.assignedToday : !p.assignedToday))
            .filter((p: any) => settlementStatusFilter === "all" || (settlementStatusFilter === "pending" ? p.assignedToday && p.paymentStatus !== "paid" : settlementStatusFilter === "paid" ? p.paymentStatus === "paid" : !p.assignedToday))
            .filter((p: any) => settlementTab === "all" || (settlementTab === "pending" ? p.assignedToday && p.paymentStatus !== "paid" : settlementTab === "paid" ? p.paymentStatus === "paid" : true));
          const selected = filtered.find((p: any) => p.deliveryPartnerId === selectedSettlementPartnerId) || filtered[0] || null;
          return <>
            <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
              {[
                {label:"Delivery Partners",value:partners.length,icon:Users,tone:"bg-emerald-50 text-emerald-700"},
                {label:"Assigned Today",value:assigned.length,icon:Truck,tone:"bg-blue-50 text-blue-700"},
                {label:"Total to Pay",value:`₹${totalPayable.toLocaleString("en-IN")}`,icon:Wallet,tone:"bg-amber-50 text-amber-700"},
                {label:"Paid to Partners",value:`₹${paidTotal.toLocaleString("en-IN")}`,icon:CheckCircle2,tone:"bg-emerald-50 text-emerald-700"},
                {label:"Available Hub Funding",value:`₹${Number(hubFundRequestsQuery.data?.availableAmount || 0).toLocaleString("en-IN")}`,icon:Building2,tone:"bg-sky-50 text-sky-700"},
              ].map((item:any) => { const Icon=item.icon; return <Card key={item.label}><CardContent className="flex items-center gap-3 p-3"><span className={`rounded-xl p-2.5 ${item.tone}`}><Icon className="h-5 w-5"/></span><div className="min-w-0"><p className="text-xs text-muted-foreground">{item.label}</p><p className="text-xl font-bold tabular-nums">{item.value}</p></div></CardContent></Card>; })}
            </div>
            <Card className="border-violet-200 shadow-sm">
              <CardHeader className="pb-3"><CardTitle className="flex flex-wrap items-center justify-between gap-2">Request Local Hub Partner Payment Funding from Main Warehouse <Badge variant="secondary">Before partner payment</Badge></CardTitle><CardDescription>Request internal funding for eligible unpaid delivery partners. Each assigned partner is payable ₹1,000 for the working day, regardless of the number of orders delivered.</CardDescription></CardHeader>
              <CardContent className="space-y-4">
                <div className="rounded-lg border p-3 space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div><p className="text-sm font-semibold">Local Hub bank account for Main Warehouse funding</p><p className="text-xs text-muted-foreground">This is the Local Hub's own beneficiary account, separate from the Main Warehouse bank account.</p></div>
                    <Badge variant={savedHubBank?.verificationStatus === "confirmed" ? "success" : savedHubBank ? "warning" : "secondary"}>{savedHubBank?.verificationStatus === "confirmed" ? "Confirmed" : savedHubBank ? "Pending confirmation" : "Not added"}</Badge>
                  </div>
                  {hubBankAccountQuery.isLoading ? <p className="text-sm text-muted-foreground">Loading Local Hub bank details…</p> : savedHubBank?.maskedAccountNumber ? <>
                    <div className="rounded-lg border border-emerald-200 bg-emerald-50/60 p-3 dark:bg-emerald-950/10">
                      <p className="text-sm font-semibold">{savedHubBank.accountHolderName}</p><p className="text-sm text-muted-foreground">{savedHubBank.bankName} · Account {savedHubBank.maskedAccountNumber}</p><p className="text-xs text-muted-foreground">IFSC: {savedHubBank.ifscCode}</p>
                      {savedHubBank.verificationStatus !== "confirmed" ? <div className="mt-3 flex flex-wrap items-end gap-2"><label className="min-w-[220px] flex-1 text-xs font-medium">Re-enter saved account number<Input type="password" inputMode="numeric" autoComplete="off" value={confirmHubBankNumber} onChange={event=>setConfirmHubBankNumber(event.target.value)} placeholder="Enter account number"/></label><Button size="sm" disabled={confirmHubBankAccount.isPending || confirmHubBankNumber.trim().length<6} onClick={()=>confirmHubBankAccount.mutate()}>{confirmHubBankAccount.isPending ? "Confirming…" : "Confirm account"}</Button></div> : <p className="mt-2 text-xs font-medium text-emerald-700">Bank account confirmed. You can submit funding requests.</p>}
                    </div>
                    <Button type="button" size="sm" variant="outline" onClick={()=>{setHubBankDraft({accountHolderName:"",bankName:"",accountNumber:"",ifscCode:""});setConfirmHubBankNumber("");}}>Update bank account</Button>
                  </> : null}
                  {(!savedHubBank?.maskedAccountNumber || hubBankDraft.accountNumber) && <div className="space-y-3">
                    <div className="grid gap-3 sm:grid-cols-2">
                      <label className="text-xs font-medium">Account holder name<Input value={hubBankDraft.accountHolderName} onChange={event=>setHubBankDraft(current=>({...current,accountHolderName:event.target.value}))} placeholder="Name as per bank account"/></label>
                      <label className="text-xs font-medium">Bank name<Input value={hubBankDraft.bankName} onChange={event=>setHubBankDraft(current=>({...current,bankName:event.target.value}))} placeholder="Bank name"/></label>
                      <label className="text-xs font-medium">Account number<Input type="password" inputMode="numeric" autoComplete="off" value={hubBankDraft.accountNumber} onChange={event=>setHubBankDraft(current=>({...current,accountNumber:event.target.value.replace(/\\D/g,"")}))} placeholder="Bank account number"/></label>
                      <label className="text-xs font-medium">IFSC code<Input value={hubBankDraft.ifscCode} onChange={event=>setHubBankDraft(current=>({...current,ifscCode:event.target.value.toUpperCase()}))} maxLength={11} placeholder="11-character IFSC"/></label>
                    </div>
                    <Button size="sm" variant="outline" disabled={saveHubBankAccount.isPending || hubBankDraft.accountHolderName.trim().length<2 || hubBankDraft.bankName.trim().length<2 || hubBankDraft.accountNumber.trim().length<6 || !/^[A-Z]{4}0[A-Z0-9]{6}$/.test(hubBankDraft.ifscCode.trim().toUpperCase())} onClick={()=>saveHubBankAccount.mutate()}>{saveHubBankAccount.isPending ? "Saving…" : "Save Local Hub bank details"}</Button>
                    <p className="text-xs text-muted-foreground">Saving or changing account details resets confirmation. Confirm the newly saved account before submitting a request.</p>
                  </div>}
                </div>
                <div className="grid gap-3 sm:grid-cols-3">
                  <div className="rounded-lg bg-muted/50 p-3"><p className="text-xs text-muted-foreground">Eligible partner balances to pay</p><p className="mt-1 text-xl font-semibold">{payable.length} partner(s) · ₹{totalPayable.toLocaleString("en-IN")}</p></div>
                  <div className="rounded-lg bg-muted/50 p-3"><p className="text-xs text-muted-foreground">Available Local Hub allocation</p><p className="mt-1 text-xl font-semibold">₹{Number(hubFundRequestsQuery.data?.availableAmount || 0).toLocaleString("en-IN")}</p></div>
                  <div className="rounded-lg border border-violet-300 bg-violet-50 p-3 dark:bg-violet-950/20"><p className="text-xs text-muted-foreground">Funding required for unallocated settlements</p><p className="mt-1 text-2xl font-bold text-violet-800 dark:text-violet-300">₹{fundingRequestAmount.toLocaleString("en-IN")}</p><p className="text-xs text-muted-foreground">{fundingPartners.length} partner(s) × ₹1,000 fixed daily rate</p></div>
                </div>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-[minmax(0,0.9fr)_minmax(0,1.1fr)_auto] sm:items-start">
                  <div className="flex min-w-0 flex-col gap-1">
                    <label className="text-sm font-medium" htmlFor="hub-funding-request-amount">Funding request amount (₹)</label>
                    <Input id="hub-funding-request-amount" className="w-full" value={String(fundingRequestAmount)} readOnly/>
                    <p className="min-h-4 text-xs font-normal text-muted-foreground">Automatically calculated from eligible unpaid partners without an allocation.</p>
                  </div>
                  <label className="flex min-w-0 flex-col gap-1 text-sm font-medium"><span>Request notes (optional)</span><Input className="w-full" value={fundRequestDescription} onChange={event=>setFundRequestDescription(event.target.value)} placeholder="Settlement date or supporting note"/></label>
                  <Button className="w-full self-end sm:w-auto" disabled={!fundingPartners.length || savedHubBank?.verificationStatus !== "confirmed" || createHubFundRequest.isPending} onClick={()=>createHubFundRequest.mutate({workDate:settlementDate,partnerIds:fundingPartners.map((partner:any)=>partner.deliveryPartnerId),notes:fundRequestDescription.trim() || "Daily delivery partner payment funding request"})}>{createHubFundRequest.isPending?"Sending request…":"Request ₹"+fundingRequestAmount.toLocaleString("en-IN")+" from Warehouse"}</Button>
                </div>
                {savedHubBank?.verificationStatus !== "confirmed" && <p className="text-sm text-amber-700">Save and confirm the Local Hub bank account above before submitting a funding request. The request button remains disabled until confirmation.</p>}
                {fundingPartners.length===0 && <p className="text-sm text-emerald-700">All eligible partner settlements for this date are already allocated, or no partner payment is currently due.</p>}
                <div className="flex flex-wrap items-center justify-between gap-2 border-t pt-3 text-sm">
                  <div><p className="font-medium">Latest Main Warehouse request</p><p className="text-muted-foreground">{(hubFundRequestsQuery.data?.requests || []).length ? (()=>{const latest=(hubFundRequestsQuery.data.requests as any[])[0];return "₹"+Number(latest.requestedAmount||0).toLocaleString("en-IN")+" · "+new Date(latest.requestedAt||latest.createdAt).toLocaleString("en-IN")})() : "No funding request recorded yet"}</p></div>
                  <Badge variant={(hubFundRequestsQuery.data?.requests || [])[0]?.status==="approved"?"success":(hubFundRequestsQuery.data?.requests || [])[0]?.status==="rejected"?"destructive":"secondary"}>{readableStatus((hubFundRequestsQuery.data?.requests || [])[0]?.status || "not_requested")}</Badge>
                </div>
                {(hubFundRequestsQuery.data?.requests || [])[0]?.decisionNotes && <p className="text-xs text-rose-700">Warehouse response: {(hubFundRequestsQuery.data.requests as any[])[0].decisionNotes}</p>}
                <p className="text-xs text-muted-foreground">This is an internal allocation from the parent Main Warehouse to this Local Hub, not a bank transfer. Partner payments remain locked until the specific settlement allocation is approved and received in the hub ledger. Farm Collection funding and COD cash are maintained separately.</p>
              </CardContent>
            </Card>
            <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1fr)_minmax(430px,0.48fr)] 2xl:grid-cols-[minmax(0,1fr)_520px]">
                <Card className="min-w-0 overflow-hidden">
                  {incomingTab === "pending" && selectedPending.length > 1 ? <>
                    <CardHeader className="border-b bg-emerald-50/70 p-4"><div className="flex items-center justify-between gap-2"><CardTitle className="text-lg">Selected incoming transfers</CardTitle><Badge variant="success">{selectedPending.length} selected</Badge></div><CardDescription>Bulk receipt mode. Individual transfer details are hidden.</CardDescription></CardHeader>
                    <CardContent className="space-y-4 p-4">
                      <div className="grid grid-cols-3 gap-2 text-center">
                        <div className="rounded-lg border bg-muted/20 p-3"><p className="text-xl font-bold tabular-nums">{selectedPending.length}</p><p className="text-xs text-muted-foreground">Transfers</p></div>
                        <div className="rounded-lg border bg-muted/20 p-3"><p className="text-xl font-bold tabular-nums">{selectedPending.reduce((sum: number, order: any) => sum + countOrders(order), 0)}</p><p className="text-xs text-muted-foreground">Total orders</p></div>
                        <div className="rounded-lg border bg-muted/20 p-3"><p className="text-xl font-bold tabular-nums">{selectedPending.reduce((sum: number, order: any) => sum + weight(order), 0).toLocaleString("en-IN")} kg</p><p className="text-xs text-muted-foreground">Total quantity</p></div>
                      </div>
                      <p className="text-xs text-muted-foreground">Individual transfer details are hidden while multiple transfers are selected. The button below processes the complete selection together.</p>
                      <Button className="w-full" disabled={bulkReceiveSelected.isPending} onClick={() => { if (!window.confirm(`Confirm physical receipt for all ${selectedPending.length} selected transfers? Continue only after physically inspecting every selected shipment.`)) return; bulkReceiveSelected.mutate(selectedPending); }}><ClipboardCheck className="mr-2 h-4 w-4"/>{bulkReceiveSelected.isPending ? "Processing..." : `Verify & Receive All Selected (${selectedPending.length})`}</Button>
                    </CardContent>
                  </> : incomingTab === "pending" && selectedPending.length === 1 ? (() => { const activeOrder = selectedPending[0]; return <>
                    <CardHeader className="border-b bg-emerald-50/70 p-4"><div className="flex items-center justify-between gap-2"><CardTitle className="text-lg">{activeOrder.transferNumber || activeOrder.transferCode || "Incoming transfer"}</CardTitle><Badge variant="outline">{readableStatus(activeOrder.status || "Arrived")}</Badge></div><CardDescription>One transfer selected · process this transfer only.</CardDescription></CardHeader>
                    <CardContent className="space-y-4 p-4">
                      <div className="grid grid-cols-2 gap-3 text-sm"><div><p className="text-xs text-muted-foreground">From</p><p className="font-semibold">{activeOrder.sourceWarehouseName || activeOrder.warehouseName || "Main Warehouse"}</p></div><div><p className="text-xs text-muted-foreground">Packed orders</p><p className="font-semibold">{countOrders(activeOrder)}</p></div><div><p className="text-xs text-muted-foreground">Total weight</p><p className="font-semibold">{weight(activeOrder).toLocaleString("en-IN")} kg</p></div><div><p className="text-xs text-muted-foreground">Dispatched</p><p className="font-semibold">{activeOrder.dispatchedAt ? new Date(activeOrder.dispatchedAt).toLocaleString("en-IN") : "—"}</p></div></div>
                      <div className="border-t pt-3"><h3 className="mb-2 font-semibold">Packed order summary</h3><div className="overflow-hidden rounded-lg border"><table className="w-full text-xs"><thead className="bg-muted/50"><tr><th className="p-2 text-left">Product</th><th className="p-2 text-right">Packed Qty</th></tr></thead><tbody>{(activeOrder.items || []).map((item: any,index: number) => <tr key={item.itemId || item._id || index} className="border-t"><td className="p-2">{item.productName || item.name || item.product?.name || "Produce"}</td><td className="p-2 text-right">{Number(item.quantity || item.packedQuantity || item.allocatedQuantity || 0).toLocaleString("en-IN")} {item.unit || "kg"}</td></tr>)}</tbody></table></div></div>
                      <Button className="w-full" onClick={() => openReceiptForm(activeOrder)} disabled={!activeOrder.items?.length}><ClipboardCheck className="mr-2 h-4 w-4"/>Verify & Receive This Transfer</Button>
                    </CardContent>
                  </>; })() : <CardContent className="p-8 text-center text-sm text-muted-foreground">Select one pending transfer, or select multiple transfers for bulk processing.</CardContent>}
                </Card>
              <Card className="min-h-[720px] overflow-hidden border-emerald-200 shadow-sm xl:sticky xl:top-20">
                <CardHeader className="border-b bg-emerald-50/70 pb-3"><CardTitle className="flex items-center gap-2 text-base"><Wallet className="h-5 w-5 text-emerald-700"/>Settlement Operation</CardTitle><CardDescription>Review the selected partner and record their daily payment.</CardDescription></CardHeader>
                <CardContent className="space-y-5 p-5">
                  {!selected ? <div className="rounded-lg border border-dashed p-8 text-center text-sm text-muted-foreground">Select a partner from the settlement table to view payment details.</div> : <>
                    <div className="flex items-center justify-between gap-2"><div><p className="font-bold">{selected.name}</p><p className="text-xs text-muted-foreground">{selected.partnerCode || selected.deliveryPartnerId}</p></div>{selected.paymentStatus==="paid"?<Badge variant="success">Paid</Badge>:selected.assignedToday?<Badge variant="warning">Pending Payment</Badge>:<Badge variant="secondary">Not Eligible</Badge>}</div>
                    <div className="space-y-3 rounded-lg bg-muted/40 p-4 text-sm">
                      <div className="flex justify-between gap-3"><span className="text-muted-foreground">Working Date</span><strong>{new Date(settlementDate+"T00:00:00").toLocaleDateString("en-IN")}</strong></div>
                      <div className="flex justify-between gap-3"><span className="text-muted-foreground">Assigned Orders</span><strong>{selected.assignedOrderCount ?? 0}</strong></div>
                      <div className="flex justify-between gap-3"><span className="text-muted-foreground">Delivered Orders</span><strong>{selected.deliveredCount ?? 0}</strong></div>
                      <div className="flex justify-between gap-3"><span className="text-muted-foreground">Attendance</span><strong>{selected.assignedToday?"Full Day":"Not Assigned"}</strong></div>
                      <div className="flex justify-between gap-3 border-t pt-2"><span className="font-semibold">Daily Payment</span><strong className="text-lg text-emerald-700">{selected.eligibleAmount===1000?"₹1,000":"₹0"}</strong></div>
                    </div>
                    <div className="rounded-lg border border-blue-200 bg-blue-50/60 p-4 space-y-2">
                      <p className="font-semibold text-blue-900">Funding is managed by your Main Warehouse</p>
                      <p className="text-sm text-blue-800">Select eligible unpaid partners in the table and submit a funding request. Your parent warehouse reviews and allocates funds. You can record partner payments only after funds are allocated.</p>
                      <p className="text-xs text-blue-700">Current allocated balance: ₹{Number(hubFundRequestsQuery.data?.availableAmount || 0).toLocaleString("en-IN")}</p>
                    </div>
                    <div className="space-y-3 border-t pt-4">
                      <p className="font-semibold">Record Partner Payment</p>
                      {selected.paymentStatus === "paid" ? <p className="rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-800">₹1,000 payment is already recorded for this partner and work date.</p> : selected.fundingStatus === "allocated" ? <>
                        <label className="block space-y-1 text-sm"><span className="font-medium">Payment method</span><select className="h-10 w-full rounded-md border bg-background px-3" value={settlementPaymentMethod[selected.deliveryPartnerId] || "upi"} onChange={event=>setSettlementPaymentMethod(current=>({...current,[selected.deliveryPartnerId]:event.target.value}))}><option value="upi">UPI</option><option value="bank_transfer">Bank Transfer</option><option value="cash">Cash</option></select></label>
                        <label className="block space-y-1 text-sm"><span className="font-medium">Transaction reference (required for UPI / bank transfer)</span><Input value={settlementReferences[selected.deliveryPartnerId] || ""} onChange={event=>setSettlementReferences(current=>({...current,[selected.deliveryPartnerId]:event.target.value}))} placeholder="UPI UTR / bank reference"/></label>
                        <Button className="w-full bg-emerald-700 hover:bg-emerald-800" disabled={payDailySettlement.isPending || ((settlementPaymentMethod[selected.deliveryPartnerId] || "upi") !== "cash" && !(settlementReferences[selected.deliveryPartnerId] || "").trim())} onClick={()=>payDailySettlement.mutate({partnerId:selected.deliveryPartnerId,method:settlementPaymentMethod[selected.deliveryPartnerId] || "upi",reference:settlementReferences[selected.deliveryPartnerId] || ""})}>{payDailySettlement.isPending ? "Recording payment…" : "Confirm ₹1,000 Partner Payment"}</Button>
                      </> : <p className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">{selected.assignedToday ? "This partner's settlement has not yet been allocated by the Main Warehouse. Payment is locked until allocation is available." : "A confirmed delivery assignment is required to qualify for the ₹1,000 daily payment."}</p>}
                    </div>
                    <div className="space-y-2 border-t pt-4">
                      <p className="font-semibold">Funding Request History</p>
                      {hubFundRequestsQuery.isLoading ? <p className="text-sm text-muted-foreground">Loading requests…</p> : (hubFundRequestsQuery.data?.requests || []).length ? (hubFundRequestsQuery.data.requests as any[]).slice(0,6).map((request:any)=><div key={request.id} className="rounded-lg border p-3 text-sm"><div className="flex items-center justify-between gap-2"><strong>{request.workDate}</strong><Badge variant={request.status==="approved"?"success":request.status==="rejected"?"destructive":"warning"}>{readableStatus(request.status)}</Badge></div><div className="mt-1 flex justify-between"><span className="text-muted-foreground">Requested</span><strong>₹{Number(request.requestedAmount).toLocaleString("en-IN")}</strong></div><div className="flex justify-between"><span className="text-muted-foreground">Approved</span><strong>₹{Number(request.approvedAmount).toLocaleString("en-IN")}</strong></div>{request.decisionNotes && <p className="mt-1 text-xs text-muted-foreground">{request.decisionNotes}</p>}</div>) : <p className="text-sm text-muted-foreground">No funding requests submitted yet.</p>}
                    </div>
                    </>}
                </CardContent>
              </Card>
            </div>
          </>;
        })()}
      </section>}
      {!result.mustChangePassword && activeView === "dashboard" && <>
        <Card className="overflow-hidden rounded-xl border-primary/15 bg-gradient-to-r from-primary/[0.06] to-transparent shadow-sm"><CardContent className="flex flex-col gap-4 p-5 sm:flex-row sm:items-center sm:justify-between"><div className="flex items-start gap-3"><div className="rounded-xl bg-primary/10 p-3 text-primary"><Warehouse className="h-6 w-6"/></div><div><p className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">Your assigned facility</p><h2 className="mt-1 text-xl font-bold">{hub.name || "Local hub"}</h2><p className="mt-1 flex items-start gap-1.5 text-sm text-muted-foreground"><MapPin className="mt-0.5 h-4 w-4 shrink-0"/>{[displayLocation(hub.address), displayLocation(hub.taluk), displayLocation(hub.district), displayLocation(hub.state)].filter(Boolean).join(", ") || "Hub location details are not available. Ask the warehouse manager to update the hub address."}</p></div></div><Badge variant="outline" className="w-fit">Local Hub Manager</Badge></CardContent></Card>
        <div className="grid gap-3 sm:grid-cols-3">
          {[["Incoming", (result.counts || {}).incoming ?? 0, "Awaiting physical receipt", PackageCheck], ["Received", (result.counts || {}).received ?? 0, "Receipt confirmed", ClipboardCheck], ["Published", (result.counts || {}).published ?? 0, "Available to delivery partners", Truck]].map(([label, value, hint, Icon]: any) => <Card key={String(label)} className="rounded-xl shadow-sm"><CardContent className="flex items-center gap-3 p-4"><div className="rounded-lg bg-muted p-2.5"><Icon className="h-5 w-5 text-primary"/></div><div className="min-w-0"><p className="text-sm text-muted-foreground">{label}</p><p className="text-2xl font-bold tabular-nums">{value}</p><p className="text-xs text-muted-foreground">{hint}</p></div></CardContent></Card>)}
        </div>
      </>}
      {!result.mustChangePassword && isDeliveryOperationsView && (() => {
        const deliveryOrders = orders.filter((order: any) => ["received", "ready_for_delivery", "published", "assigned", "out_for_delivery", "picked_up", "in_transit"].includes(String(order.status || "").toLowerCase()) || Boolean(order.receivedAt || order.receiptConfirmedAt));
        const routeMap = new Map<string, any[]>();
        deliveryOrders.forEach((order: any) => {
          const key = orderRouteArea(order);
          if (!routeMap.has(key)) routeMap.set(key, []);
          routeMap.get(key)!.push(order);
        });
        const routeColors = ["#7e22ce", "#15803d", "#0284c7", "#d97706", "#db2777", "#0f766e"];
        const routeGroups = Array.from(routeMap.entries()).sort((a, b) => a[0].localeCompare(b[0])).map(([area, items], index) => ({ id: "route-" + (index + 1), label: "Route " + (index + 1), area, color: routeColors[index % routeColors.length], orders: items, weight: items.reduce((sum: number, order: any) => sum + Number(order.totalWeight || order.quantity || (order.items || []).reduce((s: number, item: any) => s + Number(item.quantity || item.packedQuantity || 0), 0)), 0), packages: items.length }));
        const activeRoute = routeGroups.find((group) => group.id === selectedDeliveryRouteId) || routeGroups[0] || null;
        const orderRouteLookup = new Map<string, any>();
        routeGroups.forEach((group) => group.orders.forEach((order: any) => orderRouteLookup.set(String(order.orderId || order._id), group)));
        const normalizeDeliveryAddress = (value: string) => value
          .toLowerCase()
          .replace(/[^\\p{L}\\p{N}]+/gu, " ")
          .replace(/\\b(india|tamil nadu)\\b/g, "")
          .replace(/\\s+/g, " ")
          .trim();
        // A saved GPS pin can be stale or refer to an old address. The
        // customer delivery address is the source of truth for map placement.
        // Group identical normalized addresses so two orders for one doorstep
        // render as one customer destination instead of two different pins.
        const addressGroups = new Map<string, { address: string; orders: any[]; group: any }>();
        deliveryOrders.forEach((order: any) => {
          const address = orderDeliveryAddress(order);
          const key = normalizeDeliveryAddress(address);
          if (!key) return;
          const group = orderRouteLookup.get(String(order.orderId || order._id));
          const groupKey = String(group?.id || "unassigned") + "::" + key;
          if (!addressGroups.has(groupKey)) addressGroups.set(groupKey, { address, orders: [], group });
          addressGroups.get(groupKey)!.orders.push(order);
        });
        const orderMarkers = Array.from(addressGroups.entries()).map(([key, entry], index) => ({
          id: "customer-destination-" + index,
          title: entry.orders.length > 1
            ? entry.orders.length + " orders · " + (entry.group?.label || "Customer destination")
            : String(entry.orders[0]?.orderNumber || entry.orders[0]?.orderId || "Customer order"),
          label: String(entry.orders.length),
          displayLabel: (entry.group?.label || "Route") + " · " + entry.orders.length + " order(s)",
          info: [entry.group?.label, entry.address, entry.orders.map((order: any) => order.orderNumber || order.orderId).filter(Boolean).join(", ")].filter(Boolean).join(" · "),
          // Delivery address is authoritative. Older customer GPS fields may
          // be stale or may describe a pickup/warehouse rather than doorstep.
          address: entry.address,
          color: entry.group?.color || "#15803d",
          routeKey: entry.group?.id,
          markerType: "destination",
        }));
        // Build a locality-first source query. The saved hub GPS for this
        // facility was found to be outside the district, and geocodedAddress
        // may begin with a business landmark rather than the locality.
        const hubLocality = String(hub.name || hub.address?.locality || hub.address?.town || hub.address?.city || "").trim();
        const hubDistrict = String(hub.district || hub.address?.district || "").trim();
        const hubState = String(hub.state || hub.address?.state || "Tamil Nadu").trim();
        const hubAddress = [hubLocality, hubDistrict, hubState, "India"].filter(Boolean).join(", ");
        const markers = [
          ...(hubAddress ? [{ id: "local-hub-origin", title: (hub.name || "Local Hub") + " · Dispatch origin", label: "HUB", displayLabel: "Local Hub", info: "Dispatch origin for the delivery routes", address: hubAddress, color: "#15803d", markerType: "source" }] : []),
          ...orderMarkers,
        ];
        const mapCenter = { lat: 10.85, lng: 78.7 };
        const routeSegments = routeGroups.map((group) => {
          const destinations = Array.from(new Map(group.orders
            .map((order: any) => orderDeliveryAddress(order))
            .filter((address: string) => Boolean(normalizeDeliveryAddress(address)))
            .map((address: string) => [normalizeDeliveryAddress(address), address] as [string, string])
          ).values());
          // Route every stop from the same verified address used by its marker.
          // Do not route through old/stale customer GPS coordinates.
          const points = [
            ...(hubAddress ? [{ address: hubAddress }] : []),
            ...destinations.map((address) => ({ address })),
          ];
          return { id: group.id, title: group.label + " · " + group.area, info: group.orders.length + " customer order(s) · " + group.area, color: group.color, points };
        }).filter((segment) => segment.points.length >= 2);
        const selectedRouteOrders = activeRoute?.orders || [];
        const routePublished = selectedRouteOrders.filter((order: any) => Boolean(order.published)).length;
        const routeReady = selectedRouteOrders.filter((order: any) => !order.published).length;
        const routeLabel = (group: any) => group.area.split(",").map((part: string) => part.trim()).filter(Boolean).slice(0, 3).map((part: string) => part.replace(/\b\w/g, (letter: string) => letter.toUpperCase())).join(", ");
        return <section className="space-y-4">
          <div className="flex flex-wrap items-end justify-between gap-3">
            <div><p className="text-xs font-semibold uppercase tracking-wide text-emerald-700">Local Hub · {hub.name || "Delivery Hub"}</p><h2 className="mt-1 text-2xl font-bold tracking-tight">Delivery Operations</h2><p className="mt-1 text-sm text-muted-foreground">Plan delivery routes, assign approved partners and dispatch received customer orders.</p></div>
            <Button variant="outline" onClick={() => qc.invalidateQueries({ queryKey: ["warehouse-local-hubs"] })}><RefreshCw className="mr-2 h-4 w-4"/>Refresh</Button>
          </div>
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
            {[
              ["Total Orders", deliveryOrders.length, Truck, "bg-emerald-50 text-emerald-700"],
              ["Total Packages", deliveryOrders.reduce((sum: number, order: any) => sum + Number(order.packageCount || 1), 0), PackageCheck, "bg-amber-50 text-amber-700"],
              ["Total Weight", deliveryOrders.reduce((sum: number, order: any) => sum + Number(order.totalWeight || order.quantity || 0), 0).toLocaleString("en-IN") + " kg", Wallet, "bg-emerald-50 text-emerald-700"],
              ["Route Groups", routeGroups.length, MapPin, "bg-violet-50 text-violet-700"],
              ["Ready to Dispatch", deliveryOrders.filter((order: any) => !order.published).length, Truck, "bg-green-50 text-green-700"],
            ].map(([label, value, Icon, tone]: any) => <Card key={label}><CardContent className="flex items-center gap-3 p-3"><div className={"rounded-xl p-3 " + tone}><Icon className="h-5 w-5"/></div><div className="min-w-0"><p className="text-xs text-muted-foreground">{label}</p><p className="mt-1 text-xl font-bold tabular-nums">{value}</p></div></CardContent></Card>)}
          </div>
          <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1.7fr)_minmax(340px,0.72fr)]">
            <div className="space-y-4">
              <Card className="overflow-hidden border-emerald-200">
                <CardHeader className="border-b bg-emerald-50/60 p-4"><CardTitle className="flex items-center gap-2"><MapPin className="h-5 w-5 text-emerald-700"/>Delivery Route Map</CardTitle><CardDescription>Each coloured road line starts at the Local Hub and follows the mapped customer stops for that route. Route numbers and stop numbers are shown on the map.</CardDescription></CardHeader>
                <CardContent className="p-3">
                  {deliveryOrders.length ? <DeliveryMap center={mapCenter} zoom={11} height="430px" markers={markers} routeSegments={routeSegments} drawRoute={false}/> : <div className="flex h-[430px] flex-col items-center justify-center rounded-lg border border-dashed text-center"><PackageCheck className="mb-2 h-9 w-9 text-muted-foreground"/><p className="font-semibold">No received orders to map</p><p className="mt-1 max-w-md text-sm text-muted-foreground">Customer orders appear after the Local Hub confirms incoming transfer receipt.</p></div>}
                  <div className="mt-3 flex flex-wrap gap-2">{routeGroups.map((group) => <span key={group.id} className="inline-flex items-center gap-2 rounded-full border px-3 py-1.5 text-xs font-medium"><span className="h-2.5 w-2.5 rounded-full" style={{backgroundColor:group.color}}/>{group.label} · {group.orders.length} orders</span>)}<span className="inline-flex items-center gap-2 rounded-full border px-3 py-1.5 text-xs"><MapPin className="h-3 w-3"/>Local Hub</span></div>
                  {deliveryOrders.some((order: any) => !orderCoordinates(order)) && <p className="mt-2 text-xs text-amber-700">{deliveryOrders.filter((order: any) => !orderCoordinates(order)).length} order(s) do not have saved coordinates and cannot yet be placed accurately on the map.</p>}
                </CardContent>
              </Card>
              <Card>
                <CardHeader className="pb-3"><div className="flex flex-wrap items-center justify-between gap-2"><div><CardTitle>Delivery Routes & Orders</CardTitle><CardDescription>Choose a route to view its customer orders and dispatch status.</CardDescription></div><Badge variant="outline">{routeGroups.length} routes · {deliveryOrders.length} orders</Badge></div></CardHeader>
                <CardContent className="space-y-3 p-3">
                  <div className="flex flex-wrap gap-2 border-b pb-3"><Button size="sm" variant="default">Route Groups ({routeGroups.length})</Button><Badge variant="outline" className="px-3 py-2">All Orders ({deliveryOrders.length})</Badge><Badge variant="outline" className="px-3 py-2">Ready ({deliveryOrders.filter((order: any) => !order.published).length})</Badge><Badge variant="outline" className="px-3 py-2">Published ({deliveryOrders.filter((order: any) => order.published).length})</Badge></div>
                  {routeGroups.length ? routeGroups.map((group) => <button type="button" key={group.id} onClick={() => setSelectedDeliveryRouteId(group.id)} className={"w-full rounded-xl border p-3 text-left transition hover:shadow-sm " + (activeRoute?.id === group.id ? "border-emerald-400 bg-emerald-50/70 ring-1 ring-emerald-200" : "bg-background")}>
                    <div className="flex flex-wrap items-center justify-between gap-3"><div className="flex min-w-0 items-center gap-3"><span className="rounded-lg px-3 py-2 text-xs font-bold text-white" style={{backgroundColor:group.color}}>{group.label}</span><div className="min-w-0"><p className="font-semibold">{routeLabel(group)} Route</p><p className="text-xs text-muted-foreground">{routeLabel(group)}</p></div></div><div className="flex flex-wrap items-center gap-4 text-xs"><span>{group.orders.length} Orders</span><span>{group.packages} Packages</span><span>{group.weight.toLocaleString("en-IN")} kg</span><Badge variant={group.orders.every((order: any) => order.published) ? "success" : "outline"}>{group.orders.every((order: any) => order.published) ? "Published" : "Ready"}</Badge><ArrowRight className="h-4 w-4"/></div></div>
                    {activeRoute?.id === group.id && <div className="mt-3 space-y-2 border-t pt-3">{group.orders.map((order: any, index: number) => <div key={String(order.orderId || order._id || index)} className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-background/90 p-2.5 text-sm"><div className="min-w-0"><p className="font-semibold">{order.orderNumber || order.orderId}</p><p className="text-xs text-muted-foreground">{orderDeliveryAddress(order) || "Delivery address unavailable"}</p></div><div className="flex items-center gap-2"><Badge variant="outline">Stop {index + 1}</Badge><Badge variant={order.published ? "success" : "warning"}>{order.published ? "Published" : "Ready"}</Badge></div></div>)}</div>}
                  </button>) : <div className="rounded-lg border border-dashed p-8 text-center text-sm text-muted-foreground">No route groups available yet.</div>}
                </CardContent>
              </Card>
            </div>
            <Card className="overflow-hidden border-emerald-200 xl:sticky xl:top-4">
              <CardHeader className="border-b bg-emerald-50/60 p-4"><CardTitle className="flex items-center gap-2"><Users className="h-5 w-5 text-emerald-700"/>Operation Panel</CardTitle><CardDescription>Assign a delivery partner to the selected route.</CardDescription></CardHeader>
              <CardContent className="space-y-4 p-4">
                <div><label className="mb-1.5 block text-xs font-semibold">Selected Route</label><select className="h-10 w-full rounded-lg border bg-background px-3 text-sm" value={activeRoute?.id || ""} onChange={(event) => setSelectedDeliveryRouteId(event.target.value)}><option value="">Select route</option>{routeGroups.map((group) => <option key={group.id} value={group.id}>{group.label} – {routeLabel(group)} ({group.orders.length} orders)</option>)}</select></div>
                <div><label className="mb-1.5 block text-xs font-semibold">Delivery Partner</label><select className="h-10 w-full rounded-lg border bg-background px-3 text-sm" value={selectedDeliveryPartnerId} onChange={(event) => setSelectedDeliveryPartnerId(event.target.value)}><option value="">Select approved delivery partner</option>{approvedHubMembers.map((partner: any) => <option key={partner.deliveryPartnerId} value={partner.deliveryPartnerId}>{partner.name} · {partner.vehicleType || "Vehicle"} · {partner.vehicleNumber || "No vehicle ID"}</option>)}</select>{hubPartnersQuery.isLoading ? <p className="mt-1 text-xs text-muted-foreground">Loading approved partners…</p> : !approvedHubMembers.length ? <p className="mt-1 text-xs text-amber-700">No approved delivery partners are linked to this Local Hub.</p> : null}</div>
                <div className="grid grid-cols-3 gap-2"><div className="rounded-xl border bg-emerald-50/50 p-3 text-center"><p className="text-xl font-bold">{selectedRouteOrders.length}</p><p className="text-[11px] text-muted-foreground">Orders</p></div><div className="rounded-xl border bg-emerald-50/50 p-3 text-center"><p className="text-xl font-bold">{activeRoute?.packages || 0}</p><p className="text-[11px] text-muted-foreground">Packages</p></div><div className="rounded-xl border bg-emerald-50/50 p-3 text-center"><p className="text-lg font-bold">{(activeRoute?.weight || 0).toLocaleString("en-IN")}</p><p className="text-[11px] text-muted-foreground">Total kg</p></div></div>
                <div className="space-y-2"><Button className="w-full" disabled={!activeRoute || !selectedDeliveryPartnerId || !selectedRouteOrders.length || dispatchDeliveryRoute.isPending || !approvedHubMembers.some((partner: any) => partner.deliveryPartnerId === selectedDeliveryPartnerId)} onClick={() => { if (!window.confirm(`Publish and assign all ${selectedRouteOrders.length} order(s) in ${activeRoute.label} to the selected delivery partner?`)) return; dispatchDeliveryRoute.mutate({routeOrders:selectedRouteOrders,partnerId:selectedDeliveryPartnerId}); }}><Truck className="mr-2 h-4 w-4"/>{dispatchDeliveryRoute.isPending ? "Assigning route..." : "Assign & Dispatch Route"}</Button><Button variant="outline" className="w-full" onClick={() => window.print()}><ClipboardCheck className="mr-2 h-4 w-4"/>Print Route Sheet</Button></div>
                <p className="rounded-lg bg-muted/40 p-3 text-xs text-muted-foreground">Orders are published and assigned individually. If one order fails, other successful assignments remain recorded and failures are reported.</p>
                <div className="border-t pt-3"><p className="text-xs font-semibold">Route status</p><div className="mt-2 flex items-center justify-between text-xs"><span>Published orders</span><strong>{routePublished} / {selectedRouteOrders.length}</strong></div><div className="mt-1 h-2 overflow-hidden rounded-full bg-muted"><div className="h-full rounded-full bg-emerald-600" style={{width:(selectedRouteOrders.length ? routePublished / selectedRouteOrders.length * 100 : 0) + "%"}}/></div><p className="mt-2 text-xs text-muted-foreground">{routeReady} order(s) still need dispatch.</p></div>
              </CardContent>
            </Card>
          </div>
        </section>;
      })()}
      {!result.mustChangePassword && isDeliveryPartnersView && <section className="w-full min-w-0"><DeliveryPartnerManagementPage /></section>}
      {!result.mustChangePassword && isReportsView && <section className="space-y-4">
        {hubReportsQuery.isLoading ? <p className="rounded-lg border p-6 text-sm text-muted-foreground">Loading Local Hub reports…</p> : hubReportsQuery.isError ? <p className="rounded-lg border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800">Could not load reports. Refresh and check the API connection.</p> : <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {[
            ["Incoming transfers", reportSummary.incomingTransfers ?? 0],
            ["Physically received orders", reportSummary.receivedOrders ?? 0],
            ["Published delivery jobs", reportSummary.publishedDeliveries ?? 0],
            ["Completed deliveries", reportSummary.deliveredOrders ?? 0],
            ["COD handover pending", "₹" + Number(reportSummary.pendingCodHandovers || 0).toLocaleString("en-IN")],
            ["COD handover confirmed", "₹" + Number(reportSummary.confirmedCodHandovers || 0).toLocaleString("en-IN")],
            ["Rejected COD handovers", reportSummary.rejectedCodHandovers ?? 0],
          ].map(([label, value]: any) => <Card key={label}><CardContent className="p-4"><div className="flex items-center gap-2 text-muted-foreground"><BarChart3 className="h-4 w-4"/><p className="text-xs">{label}</p></div><p className="mt-2 text-2xl font-bold tabular-nums">{value}</p></CardContent></Card>)}
        </div>}
      </section>}

      {!result.mustChangePassword && isIncomingView && <section className="space-y-4">
        {(() => {
          const allRows = orders.filter((order: any) => Boolean(order.transferId));
          const localDateKey = (date: Date) => {
            const year = date.getFullYear();
            const month = String(date.getMonth() + 1).padStart(2, "0");
            const day = String(date.getDate()).padStart(2, "0");
            return year + "-" + month + "-" + day;
          };
          const today = new Date();
          const startOfToday = new Date(today.getFullYear(), today.getMonth(), today.getDate());
          const yesterday = new Date(startOfToday);
          yesterday.setDate(yesterday.getDate() - 1);
          const startOfWeek = new Date(startOfToday);
          startOfWeek.setDate(startOfWeek.getDate() - ((startOfWeek.getDay() + 6) % 7));
          const startOfMonth = new Date(today.getFullYear(), today.getMonth(), 1);
          const rangeStart = incomingDateRange === "today" ? localDateKey(startOfToday)
            : incomingDateRange === "yesterday" ? localDateKey(yesterday)
            : incomingDateRange === "week" ? localDateKey(startOfWeek)
            : incomingDateRange === "month" ? localDateKey(startOfMonth) : "";
          const rows = incomingDateRange === "all" ? allRows : allRows.filter((order: any) => {
            // A transfer may be dispatched on an earlier day and arrive at
            // the Local Hub today. Pending receipt filtering must use the
            // physical arrival timestamp first, not the original dispatch date.
            const transferDate = String(
              order.arrivedAtDestination ||
              order.arrivedAtHubAt ||
              order.transferArrivedAtDestination ||
              order.receivedAt ||
              order.updatedAt ||
              order.dispatchedAt ||
              order.transferDate ||
              order.createdAt ||
              ""
            ).slice(0, 10);
            return transferDate && transferDate >= rangeStart && ((incomingDateRange !== "today" && incomingDateRange !== "yesterday") || transferDate === rangeStart);
          });
          const received = rows.filter((order: any) => ["received", "ready_for_delivery"].includes(String(order.status || "").toLowerCase()) && order.receiptStatus === "approved");
          const discrepancies = rows.filter((order: any) => order.receiptStatus === "review_required" || order.status === "receipt_review_required");
          const pending = rows.filter((order: any) => !received.includes(order) && !discrepancies.includes(order));
          const filtered = (incomingTab === "pending" ? pending : incomingTab === "received" ? received : incomingTab === "discrepancies" ? discrepancies : rows).filter((order: any) => [order.transferId, order.orderNumber, order.sourceWarehouseName, order.productSummary].join(" ").toLowerCase().includes(incomingSearch.toLowerCase()));
          const selected = filtered.find((order: any) => String(order.transferId) === String(selectedIncomingTransferId)) || filtered[0] || null;
          const pendingSelectable = pending.filter((order: any) => Boolean(order.transferId) && Array.isArray(order.items) && order.items.length > 0);
          const selectedPending = pendingSelectable.filter((order: any) => selectedIncomingTransferIds.includes(String(order.transferId)));
          const toggleIncomingSelection = (transferId: string) => setSelectedIncomingTransferIds((current) => current.includes(transferId) ? current.filter((id) => id !== transferId) : [...current, transferId]);
          const countOrders = (order: any) => Number(order.packedOrderCount || order.orderCount || 1);
          const weight = (order: any) => Number(order.totalWeight || order.quantity || (order.items || []).reduce((sum: number, item: any) => sum + Number(item.quantity || item.packedQuantity || 0), 0));
          return <>
            <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
              {[
                ["Incoming Transfers", rows.length, Truck, "bg-sky-50 text-sky-700"],
                ["Total Packed Orders", rows.reduce((sum: number, row: any) => sum + countOrders(row), 0), PackageCheck, "bg-amber-50 text-amber-700"],
                ["Received Today", received.length, CheckCircle2, "bg-emerald-50 text-emerald-700"],
                ["Pending Receipt", pending.length, PackageCheck, "bg-violet-50 text-violet-700"],
                ["Discrepancy", discrepancies.length, XCircle, "bg-rose-50 text-rose-700"],
              ].map(([label, value, Icon, tone]: any) => <Card key={label}><CardContent className="flex items-center gap-3 p-4"><div className={"rounded-xl p-3 " + tone}><Icon className="h-5 w-5"/></div><div><p className="text-xs text-muted-foreground">{label}</p><p className="mt-1 text-2xl font-bold">{value}</p></div></CardContent></Card>)}
            </div>
            <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1fr)_540px] 2xl:grid-cols-[minmax(0,1fr)_620px]">
              <Card className="min-w-0 overflow-hidden">
                <CardContent className="space-y-3 p-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap gap-2">
                      <Button size="sm" variant={incomingTab === "pending" ? "default" : "outline"} onClick={() => setIncomingTab("pending")}>Pending Receipts ({pending.length})</Button>
                      <Button size="sm" variant={incomingTab === "received" ? "default" : "outline"} onClick={() => setIncomingTab("received")}>Received ({received.length})</Button>
                      <Button size="sm" variant={incomingTab === "all" ? "default" : "outline"} onClick={() => setIncomingTab("all")}>All Receipts</Button>
                      <Button size="sm" variant={incomingTab === "discrepancies" ? "default" : "outline"} onClick={() => setIncomingTab("discrepancies")}>Discrepancies ({discrepancies.length})</Button>
                    </div>
                    <div className="flex flex-wrap items-center gap-2"><select aria-label="Transfer date range" value={incomingDateRange} onChange={(event) => setIncomingDateRange(event.target.value)} className="h-9 rounded-md border bg-background px-3 text-sm"><option value="today">Today</option><option value="yesterday">Yesterday</option><option value="week">This week</option><option value="month">This month</option><option value="all">All dates</option></select><Button variant="outline" onClick={() => hubsQuery.refetch()} disabled={hubsQuery.isFetching}><RefreshCw className={"mr-2 h-4 w-4 " + (hubsQuery.isFetching ? "animate-spin" : "")}/>Refresh</Button></div>
                  </div>
                  <Input value={incomingSearch} onChange={(event) => setIncomingSearch(event.target.value)} placeholder="Search transfer, order or warehouse..." className="w-full"/>
                  {incomingTab === "pending" && <div className="flex flex-wrap items-center gap-2 rounded-lg border bg-muted/20 p-2">
                    <Button size="sm" variant="outline" onClick={() => setSelectedIncomingTransferIds(pendingSelectable.map((order: any) => String(order.transferId)))} disabled={!pendingSelectable.length || selectedPending.length === pendingSelectable.length}>Select all</Button>
                    <Button size="sm" variant="ghost" onClick={() => setSelectedIncomingTransferIds([])} disabled={!selectedIncomingTransferIds.length}>Clear selection</Button>
                    <span className="ml-auto text-xs text-muted-foreground">{selectedPending.length} of {pendingSelectable.length} pending selected</span>
                  </div>}
                   {hubsQuery.isLoading ? <p className="p-8 text-center text-sm text-muted-foreground">Loading incoming packed transfers...</p> : filtered.length === 0 ? <div className="rounded-lg border border-dashed p-10 text-center"><PackageCheck className="mx-auto h-8 w-8 text-muted-foreground"/><p className="mt-3 font-semibold">No incoming transfers</p><p className="mt-1 text-sm text-muted-foreground">Packed Farmer Fulfillment orders will appear here after dispatch from the Main Warehouse.</p></div> : <div className="overflow-x-auto rounded-lg border"><table className="w-full min-w-[680px] text-sm"><thead className="bg-muted/50 text-left text-xs"><tr><th className="w-10 p-3">Select</th><th className="p-3">Transfer ID / Order</th><th className="p-3">From Warehouse</th><th className="p-3 text-right">Packed Orders</th><th className="p-3 text-right">Total Weight</th><th className="p-3">Status</th></tr></thead><tbody>{filtered.map((order: any) => <tr key={order.transferId} onClick={() => setSelectedIncomingTransferId(String(order.transferId))} className={"cursor-pointer border-t hover:bg-muted/40 " + (selected && selected.transferId === order.transferId ? "bg-emerald-50/70" : "")}><td className="p-3" onClick={(event) => event.stopPropagation()}>{pending.includes(order) ? <input aria-label={`Select transfer ${order.transferNumber || order.transferId}`} type="checkbox" className="h-4 w-4 accent-emerald-700" checked={selectedIncomingTransferIds.includes(String(order.transferId))} onChange={() => { toggleIncomingSelection(String(order.transferId)); setSelectedIncomingTransferId(String(order.transferId)); }}/> : <span className="text-muted-foreground">—</span>}</td><td className="p-3"><p className="font-semibold text-emerald-700">{order.transferNumber || order.transferCode || String(order.transferId).slice(-8).toUpperCase()}</p><p className="text-xs text-muted-foreground">{order.orderNumber || "Order reference unavailable"}</p></td><td className="p-3">{order.sourceWarehouseName || order.warehouseName || "Main Warehouse"}</td><td className="p-3 text-right font-semibold">{countOrders(order)}</td><td className="p-3 text-right">{weight(order).toLocaleString("en-IN")} kg</td><td className="p-3"><Badge variant={received.includes(order) ? "success" : discrepancies.includes(order) ? "destructive" : "outline"}>{received.includes(order) ? "Received" : discrepancies.includes(order) ? "Discrepancy" : readableStatus(order.status || "Pending")}</Badge></td></tr>)}</tbody></table></div>}
                 </CardContent>
               </Card>
               <Card className="min-w-0 overflow-hidden border-emerald-200 shadow-sm">
                 {incomingTab === "pending" && selectedPending.length > 1 ? <>
                   <CardHeader className="border-b bg-emerald-50/70 p-4">
                     <div className="flex items-center justify-between gap-2"><CardTitle className="text-lg">Bulk receipt operation</CardTitle><Badge variant="success">{selectedPending.length} selected</Badge></div>
                     <CardDescription>Only the transfers selected in the left panel are included in this operation.</CardDescription>
                   </CardHeader>
                   <CardContent className="space-y-4 p-4">
                     <div className="grid grid-cols-3 gap-2 text-center">
                       <div className="rounded-lg border bg-muted/20 p-3"><p className="text-xl font-bold tabular-nums">{selectedPending.length}</p><p className="text-xs text-muted-foreground">Transfers</p></div>
                       <div className="rounded-lg border bg-muted/20 p-3"><p className="text-xl font-bold tabular-nums">{selectedPending.reduce((sum: number, order: any) => sum + countOrders(order), 0)}</p><p className="text-xs text-muted-foreground">Total orders</p></div>
                       <div className="rounded-lg border bg-muted/20 p-3"><p className="text-xl font-bold tabular-nums">{selectedPending.reduce((sum: number, order: any) => sum + weight(order), 0).toLocaleString("en-IN")} kg</p><p className="text-xs text-muted-foreground">Total quantity</p></div>
                     </div>
                     <div className="space-y-2 rounded-lg border p-3">
                       <p className="text-sm font-semibold">Selected transfers</p>
                       {selectedPending.map((order: any) => <div key={order.transferId} className="flex items-center justify-between gap-3 border-t py-2 text-sm"><div className="min-w-0"><p className="truncate font-medium">{order.transferNumber || order.transferCode || String(order.transferId).slice(-8).toUpperCase()}</p><p className="text-xs text-muted-foreground">{order.orderNumber || "Order reference unavailable"}</p></div><span className="shrink-0 text-right text-xs text-muted-foreground">{countOrders(order)} orders · {weight(order).toLocaleString("en-IN")} kg</span></div>)}
                     </div>
                     <p className="text-xs text-muted-foreground">Each selected transfer is submitted separately. Any failed receipt is reported without marking it as received.</p>
                     <Button className="w-full" disabled={bulkReceiveSelected.isPending} onClick={() => { if (!window.confirm(`Confirm physical receipt for all ${selectedPending.length} selected transfer(s)? Continue only after inspecting every selected shipment.`)) return; bulkReceiveSelected.mutate(selectedPending); }}><ClipboardCheck className="mr-2 h-4 w-4"/>{bulkReceiveSelected.isPending ? "Processing selected transfers..." : `Process All Selected Transfers (${selectedPending.length})`}</Button>
                   </CardContent>
                 </> : incomingTab === "pending" && selectedPending.length === 1 ? (() => { const activeOrder = selectedPending[0]; return <>
                   <CardHeader className="border-b bg-emerald-50/70 p-4">
                     <div className="flex items-center justify-between gap-2"><CardTitle className="text-lg">{activeOrder.transferNumber || activeOrder.transferCode || "Incoming transfer"}</CardTitle><Badge variant={received.includes(activeOrder) ? "success" : discrepancies.includes(activeOrder) ? "destructive" : "outline"}>{received.includes(activeOrder) ? "Received" : discrepancies.includes(activeOrder) ? "Discrepancy" : readableStatus(activeOrder.status || "Arrived")}</Badge></div>
                     <CardDescription>One transfer selected · only this transfer will be processed.</CardDescription>
                   </CardHeader>
                   <CardContent className="space-y-4 p-4">
                     <div className="grid grid-cols-2 gap-3 text-sm"><div><p className="text-xs text-muted-foreground">From</p><p className="font-semibold">{activeOrder.sourceWarehouseName || activeOrder.warehouseName || "Main Warehouse"}</p></div><div><p className="text-xs text-muted-foreground">Packed orders</p><p className="font-semibold">{countOrders(activeOrder)}</p></div><div><p className="text-xs text-muted-foreground">Total weight</p><p className="font-semibold">{weight(activeOrder).toLocaleString("en-IN")} kg</p></div><div><p className="text-xs text-muted-foreground">Dispatched</p><p className="font-semibold">{activeOrder.dispatchedAt ? new Date(activeOrder.dispatchedAt).toLocaleString("en-IN") : "—"}</p></div></div>
                     <div className="border-t pt-3"><h3 className="mb-2 font-semibold">Packed order summary</h3><div className="overflow-hidden rounded-lg border"><table className="w-full text-xs"><thead className="bg-muted/50"><tr><th className="p-2 text-left">Product</th><th className="p-2 text-right">Packed Qty</th></tr></thead><tbody>{(activeOrder.items || []).map((item: any,index: number) => <tr key={item.itemId || item._id || index} className="border-t"><td className="p-2">{item.productName || item.name || item.product?.name || "Produce"}</td><td className="p-2 text-right">{Number(item.expectedQuantity ?? item.quantity ?? item.packedQuantity ?? item.allocatedQuantity ?? 0).toLocaleString("en-IN")} {item.unit || "kg"}</td></tr>)}</tbody></table></div></div>
                     {!received.includes(activeOrder) && <Button className="w-full" onClick={() => openReceiptForm(activeOrder)} disabled={!activeOrder.items?.length}><ClipboardCheck className="mr-2 h-4 w-4"/>Verify & Receive This Transfer</Button>}
                   </CardContent>
                 </>; })() : <CardContent className="p-8 text-center text-sm text-muted-foreground"><PackageCheck className="mx-auto mb-3 h-8 w-8 opacity-60"/><p className="font-medium">No incoming transfer selected</p><p className="mt-1">Select one transfer in the left panel to see its receipt details, or select multiple transfers to process them together.</p></CardContent>}
               </Card>
            </div>
          </>;
        })()}
        {selectedReceipt && <Card className="border-emerald-300"><CardHeader className="border-b bg-emerald-50/60"><CardTitle>Verify & Receive — {selectedReceipt.transferNumber || selectedReceipt.orderNumber || "Incoming transfer"}</CardTitle><CardDescription>These orders were already packed at the Main Warehouse. Confirm physical quantities and inspect packaging and produce quality at arrival.</CardDescription></CardHeader><CardContent className="space-y-4 p-4"><div className="overflow-x-auto rounded-lg border"><table className="w-full min-w-[760px] text-sm"><thead className="bg-muted/50 text-left text-xs"><tr><th className="p-3">Packed product</th><th className="p-3 text-right">Packed qty</th><th className="p-3">Received qty</th><th className="p-3">Damaged</th><th className="p-3">Rejected</th></tr></thead><tbody>{receiptItems.map((item: any,index: number) => <tr key={item.itemId || index} className="border-t"><td className="p-3"><p className="font-semibold">{item.productName || selectedReceipt.items?.[index]?.productName || "Produce"}</p><p className="text-xs text-muted-foreground">{item.unit || selectedReceipt.items?.[index]?.unit || "kg"}</p></td><td className="p-3 text-right font-semibold">{selectedReceipt.items?.[index]?.expectedQuantity || selectedReceipt.items?.[index]?.quantity || "—"}</td>{(["receivedQuantity","damagedQuantity","rejectedQuantity"] as const).map((field) => <td key={field} className="p-3"><Input type="number" min="0" step="0.001" value={item[field]} onChange={(event) => setReceiptItems((current) => current.map((row,rowIndex) => rowIndex === index ? {...row,[field]:event.target.value}:row))} className="w-28"/></td>)}</tr>)}</tbody></table></div><Input value={receiptNotes} onChange={(event) => setReceiptNotes(event.target.value)} placeholder="Receipt notes / shortages / damage details"/><label className="flex cursor-pointer items-start gap-2 rounded-lg border p-3 text-sm"><input type="checkbox" className="mt-1 h-4 w-4 accent-emerald-700" checked={receiptQualityApproved} onChange={(event) => setReceiptQualityApproved(event.target.checked)}/><span><strong>Physical quantity and quality verified</strong><span className="mt-0.5 block text-xs text-muted-foreground">Confirm only if all packed quantities match and produce is accepted. Discrepancies keep the transfer blocked for review.</span></span></label><div className="flex justify-end gap-2"><Button variant="outline" onClick={() => setSelectedReceipt(null)}>Cancel</Button><Button disabled={receive.isPending || !receiptItems.length || receiptItems.some((item: any) => [item.receivedQuantity,item.damagedQuantity,item.rejectedQuantity].some((value: string) => value === "" || !Number.isFinite(Number(value)) || Number(value) < 0))} onClick={() => receive.mutate()}>{receive.isPending ? "Saving receipt..." : "Confirm Receipt"}</Button></div></CardContent></Card>}
      </section>}
</> : <>
      <Card><CardHeader><CardTitle className="flex items-center gap-2"><Plus className="h-5 w-5" />Create Local Hub and Manager</CardTitle><CardDescription>Creates a hub under your warehouse and a manager login with the existing warehouse role. The manager's temporary login credentials are emailed to the registered address. Email delivery requires valid SMTP settings.</CardDescription></CardHeader><CardContent>
        <form className="grid gap-4 md:grid-cols-2" onSubmit={(event) => { event.preventDefault(); createHub.mutate(); }}>
          <div className="space-y-1"><label className="text-sm font-medium">Hub name</label><Input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} placeholder="Coimbatore Local Hub" required /></div>
          <div className="space-y-1"><label className="text-sm font-medium">District</label><Input value={form.district} onChange={(e) => setForm({ ...form, district: e.target.value })} required /></div>
          <div className="space-y-1"><label className="text-sm font-medium">State</label><Input value={form.state} onChange={(e) => setForm({ ...form, state: e.target.value })} required /></div>
          <div className="space-y-1"><label className="text-sm font-medium">Capacity (project units)</label><Input type="number" min="1" value={form.capacity} onChange={(e) => setForm({ ...form, capacity: e.target.value })} required /></div>
          <div className="space-y-1 md:col-span-2"><label className="text-sm font-medium">Pickup service areas (villages / localities)</label><Input value={form.serviceAreas} onChange={(e) => setForm({ ...form, serviceAreas: e.target.value })} placeholder="Manachanallur, Samayapuram, Siruganur" /><p className="text-xs text-muted-foreground">Enter comma-separated villages/localities this hub explicitly serves. Explicit coverage takes priority over radius matching.</p></div>
          <div className="space-y-1"><label className="text-sm font-medium">GPS fallback radius (km)</label><Input type="number" min="1" max="100" value={form.pickupRadiusKm} onChange={(e) => setForm({ ...form, pickupRadiusKm: e.target.value })} required /><p className="text-xs text-muted-foreground">Used only when a farm is not in an explicitly assigned service area and both farm and hub have verified GPS coordinates.</p></div>
          <div className="space-y-1 md:col-span-2"><label className="text-sm font-medium">Full address</label><Input value={form.address} onChange={(e) => setForm({ ...form, address: e.target.value })} placeholder="Street, area, landmark or pincode" required /><p className="text-xs text-muted-foreground">Map coordinates are generated automatically from this address. Enter an accurate address so distance and routing workflows use the correct location.</p></div>
          <div className="space-y-1"><label className="text-sm font-medium">Manager name</label><Input value={form.managerName} onChange={(e) => setForm({ ...form, managerName: e.target.value })} required /></div>
          <div className="space-y-1"><label className="text-sm font-medium">Username</label><Input value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} autoComplete="off" required /></div>
          <div className="space-y-1 md:col-span-2"><label className="text-sm font-medium">Manager email (used to sign in)</label><Input type="email" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} required /></div>
          <div className="md:col-span-2"><Button type="submit" disabled={!canCreate || createHub.isPending}><Warehouse className="mr-2 h-4 w-4" />{createHub.isPending ? "Creating…" : "Create Hub and Manager Account"}</Button></div>
        </form>
      </CardContent></Card>
      {credentialData?.temporaryPassword && <Card className="border-emerald-300"><CardHeader><CardTitle className="flex items-center gap-2"><CheckCircle2 className="h-5 w-5 text-emerald-700" />Hub Created Successfully</CardTitle><CardDescription>{credentialData.emailSent ? `Login credentials were emailed to ${credentialData.manager?.email}.` : "The credential email was not sent. Check SMTP settings and securely share the temporary password below."} Ask the manager to change the password after signing in.</CardDescription></CardHeader><CardContent className="space-y-3"><div className="rounded-lg bg-muted p-3 text-sm"><p><strong>Hub:</strong> {credentialData.hub?.name}</p><p><strong>Username:</strong> {credentialData.manager?.username}</p><p><strong>Sign-in email:</strong> {credentialData.manager?.email}</p><p className="mt-2 break-all"><strong>Temporary password:</strong> {credentialData.temporaryPassword}</p></div><Button variant="outline" onClick={() => { const c = credentialData; navigator.clipboard.writeText(`Hub: ${c.hub?.name}\nUsername: ${c.manager?.username}\nEmail: ${c.manager?.email}\nTemporary password: ${c.temporaryPassword}`); toast.success("Temporary credentials copied"); }}><Copy className="mr-2 h-4 w-4" />Copy credentials</Button></CardContent></Card>}
      <Card><CardHeader><CardTitle>Managed Local Hubs</CardTitle><CardDescription>Hubs created under your warehouse.</CardDescription></CardHeader><CardContent>
        {hubsQuery.isLoading ? <p className="py-6 text-sm text-muted-foreground">Loading local hubs…</p> : hubs.length === 0 ? <p className="rounded-lg border border-dashed p-8 text-center text-sm text-muted-foreground">No local hubs created yet.</p> : <div className="space-y-3">{hubs.map((item: any) => <div key={item.id} className="rounded-xl border p-4 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-3"><div><p className="font-semibold">{item.name}</p><p className="text-sm text-muted-foreground">{item.district}, {item.state}</p><p className="mt-1 text-xs text-muted-foreground">Manager: {item.manager?.name || "—"} · {item.manager?.email || "No email"}</p></div><div className="flex items-center gap-2"><Badge variant="outline">{readableStatus(item.status)}</Badge><Button size="sm" variant="outline" disabled={resendLogin.isPending || !item.manager?.email || !item.manager?.username} onClick={() => { if (window.confirm(`Generate a new temporary password and email it to ${item.manager?.email}? The manager current password will be replaced only if the email is sent successfully.`)) resendLogin.mutate(String(item.id || item._id)); }}><RefreshCw className="mr-2 h-4 w-4" />{resendLogin.isPending ? "Sending…" : "Resend Login Details"}</Button></div></div>
          {(() => { const id = String(item.id || item._id); const draft = coverageDrafts[id] || { serviceAreas: (item.serviceAreas || []).join(", "), pickupRadiusKm: String(item.pickupRadiusKm || 15) }; return <div className="grid gap-3 rounded-lg bg-muted/30 p-3 md:grid-cols-[minmax(0,1fr)_150px_auto] md:items-end">
            <div className="space-y-1"><label className="text-xs font-medium">Pickup service areas</label><Input value={draft.serviceAreas} onChange={(e) => setCoverageDrafts((current) => ({ ...current, [id]: { ...draft, serviceAreas: e.target.value } }))} placeholder="Village/locality names, comma-separated" /></div>
            <div className="space-y-1"><label className="text-xs font-medium">Fallback radius (km)</label><Input type="number" min="1" max="100" value={draft.pickupRadiusKm} onChange={(e) => setCoverageDrafts((current) => ({ ...current, [id]: { ...draft, pickupRadiusKm: e.target.value } }))} /></div>
            <Button size="sm" disabled={updateCoverage.isPending || !Number(draft.pickupRadiusKm) || Number(draft.pickupRadiusKm) < 1 || Number(draft.pickupRadiusKm) > 100} onClick={() => updateCoverage.mutate({ id, value: { serviceAreas: draft.serviceAreas.split(/[,;]+|\r?\n/).map((value) => value.trim()).filter(Boolean), pickupRadiusKm: Number(draft.pickupRadiusKm) } })}>Save pickup coverage</Button>
            <p className="text-xs text-muted-foreground md:col-span-3">Explicit locality assignments are preferred. Verified farm GPS coordinates use the radius only when no explicit hub area matches.</p>
          </div>; })()}
        </div>)}</div>}
      </CardContent></Card>
    </>}
  </div>;
}
