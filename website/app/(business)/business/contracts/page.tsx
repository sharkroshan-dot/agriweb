"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import {
  FileSignature,
  Plus,
  Loader2,
  CheckCircle2,
  Clock,
  CalendarRange,
  CalendarDays,
  IndianRupee,
  Users,
  AlertTriangle,
  ExternalLink,
  Truck,
  Package,
  MapPin,
  Search,
  RefreshCw,
  Eye,
  ChevronDown,
  BarChart3,
  ArrowLeftRight,
} from "lucide-react";
import { api } from "../../../lib/api/client";
import { formatPrice } from "../../../lib/utils";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../../components/ui/card";
import { Button } from "../../../components/ui/button";
import { Badge } from "../../../components/ui/badge";
import toast from "react-hot-toast";

interface Contract {
  id: string;
  contractNumber: string;
  farmerName: string;
  cropName: string;
  productImage?: string | null;
  quantityPerMonthKg?: number;
  quantityPerDeliveryKg?: number;
  pricePerKg: number;
  durationMonths: number;
  frequency?: string;
  recurrenceInterval?: number;
  startDate: string;
  endDate?: string;
  nextDeliveryAt?: string;
  linkedOrders?: Array<{
    id: string;
    orderNumber?: string;
    scheduledDeliveryDate?: string;
    productName?: string;
    productImage?: string | null;
    quantityKg?: number;
    confirmedQuantityKg?: number;
    packedQuantityKg?: number;
    deliveredQuantityKg?: number;
    status?: string;
    isReplacementSupply?: boolean;
  }>;
  deliveryDistrict?: string;
  deliveryCity?: string;
  status: "active" | "pending" | "paused" | "completed" | "cancelled";
  latestDeliveryStatus?: string;
  latestDeliveryDate?: string;
  deliveryHistory?: Array<{
    scheduledDate: string;
    requestedQuantityKg?: number;
    availableQuantityKg?: number;
    packedQuantityKg?: number;
    status?: string;
    readyForPickup?: boolean;
    notes?: string | null;
    resolution?: string;
    resolutionNotes?: string;
    resolvedAt?: string;
    confirmedAt?: string;
    approvedQuantityKg?: number;
    isRescheduledOccurrence?: boolean;
    rescheduledFromDate?: string;
    rescheduledTo?: string;
    replacementOrderId?: string;
    replacementQuantityKg?: number;
    replacementOrderNumber?: string;
    replacementOrderStatus?: string;
    originalOrderCancelledId?: string;
  }>;
}

interface ReplacementOffer {
  id: string;
  farmerId: string;
  farmerName: string;
  productName?: string;
  quotedQuantityKg: number;
  availableQuantityKg: number;
  liveAvailableQuantityKg?: number;
  assignableQuantityKg: number;
  shortageQuantityKg: number;
  eligible: boolean;
  ineligibleReason?: string | null;
  pricePerKg: number;
  status: string;
  quoteType?: "current" | "previously_submitted";
  stockCheckedAt?: string;
}

interface ReplacementMeta {
  scheduledDate: string;
  requestedQuantityKg: number;
  shortageKg: number;
  benchmarkPricePerKg: number;
  benchmarkQuantityKg: number;
  rfqId?: string;
  rfqNumber?: string;
  replacementSourcingOpen?: boolean;
  replacementMode?: "shortage" | "full";
  stockCheckedAt?: string;
}

export default function BusinessContractsPage() {
  const queryClient = useQueryClient();
  const autoOpenedReplacementKey = useRef<string | null>(null);
  const [requestedReplacementRoute, setRequestedReplacementRoute] = useState<{ contractId: string; scheduledDate: string } | null>(null);
  useEffect(() => {
    // Read deep-link parameters client-side to avoid forcing a Next.js
    // static-rendered page into a useSearchParams suspense boundary.
    const params = new URLSearchParams(window.location.search);
    const contractId = params.get("replacementContractId");
    const scheduledDate = params.get("scheduledDate");
    if (contractId && scheduledDate) setRequestedReplacementRoute({ contractId, scheduledDate });
  }, []);
  const { data: contractsData, isLoading } = useQuery({
    queryKey: ["businessContracts"],
    queryFn: () => api.get("/b2b/contracts"),
    retry: 1,
  });

  const apiContracts = useMemo(() => {
    const list = contractsData?.data?.contracts || contractsData?.data || [];
    return Array.isArray(list) ? list : [];
  }, [contractsData]);

  const [replacementPanelContractId, setReplacementPanelContractId] = useState<string | null>(null);
  const [replacementPanelDate, setReplacementPanelDate] = useState<string | null>(null);
  const [replacementOffers, setReplacementOffers] = useState<ReplacementOffer[]>([]);
  const [replacementMeta, setReplacementMeta] = useState<ReplacementMeta | null>(null);
  const [replacementLoading, setReplacementLoading] = useState(false);
  const [replacementRankingMode, setReplacementRankingMode] = useState<"rate" | "quantity" | "combined">("combined");
  const [contractSearch, setContractSearch] = useState("");
  const [productFilter, setProductFilter] = useState("all");
  const [farmerFilter, setFarmerFilter] = useState("all");
  const [statusFilter, setStatusFilter] = useState("all");
  const [periodFilter, setPeriodFilter] = useState("all");
  const [contractStatusTab, setContractStatusTab] = useState("all");
  const [expandedContractId, setExpandedContractId] = useState<string | null>(null);
  const [activeContractTab, setActiveContractTab] = useState<"orders" | "deliveries" | "shortfall" | "details">("orders");

  const loadReplacementOffers = async (contract: Contract, requestedScheduleDate?: string) => {
    const scheduledDate = requestedScheduleDate
      || contract.latestDeliveryDate
      || contract.deliveryHistory?.find((delivery) => ["shortage", "backup_required", "partial_approved"].includes(String(delivery.status || "").toLowerCase()))?.scheduledDate
      || (contract.nextDeliveryAt ? String(contract.nextDeliveryAt).slice(0, 10) : "");
    if (!scheduledDate) {
      toast.error("Scheduled delivery date is unavailable. Refresh the contract and try again.");
      return;
    }
    setReplacementPanelContractId(contract.id);
    setReplacementPanelDate(scheduledDate);
    const delivery = contract.deliveryHistory?.find((item) => item.scheduledDate === scheduledDate);
    const partialApproved = String(delivery?.resolution || "").toLowerCase() === "partial"
      || String(delivery?.status || "").toLowerCase() === "partial_approved";
    const replacementMode = partialApproved ? "shortage" : "full";
    setReplacementLoading(true);
    setReplacementOffers([]);
    setReplacementMeta(null);
    try {
      const response = await api.get(`/b2b/contracts/${contract.id}/replacement-offers?scheduledDate=${encodeURIComponent(scheduledDate)}&replacementMode=${replacementMode}`);
      const result = response?.data || {};
      setReplacementOffers(Array.isArray(result.offers) ? result.offers : []);
      setReplacementMeta({
        scheduledDate: String(result.scheduledDate || scheduledDate),
        requestedQuantityKg: Number(result.requestedQuantityKg || 0),
        shortageKg: Number(result.shortageKg || 0),
        replacementMode: result.replacementMode === "shortage" ? "shortage" : "full",
        benchmarkPricePerKg: Number(result.benchmarkPricePerKg || 0),
        benchmarkQuantityKg: Number(result.benchmarkQuantityKg || 0),
        rfqId: String(result.rfqId || result.data?.rfqId || ""),
        rfqNumber: String(result.rfqNumber || result.data?.rfqNumber || ""),
        replacementSourcingOpen: Boolean(result.replacementSourcingOpen || result.data?.replacementSourcingOpen),
        stockCheckedAt: result.stockCheckedAt || result.data?.stockCheckedAt,
      });
    } catch (error: any) {
      setReplacementPanelContractId(null);
      setReplacementPanelDate(null);
      toast.error(error?.message || "Could not load replacement quotes. Refresh and try again.");
    } finally {
      setReplacementLoading(false);
    }
  };

  const compareLabel = (value: number, benchmark: number, label: string) => {
    if (value < benchmark) return `${label} is below the original accepted quote`;
    if (value > benchmark) return `${label} is above the original accepted quote`;
    return `${label} matches the original accepted quote`;
  };

  const rankedReplacementOffers = useMemo(() => {
    const benchmark = Number(replacementMeta?.benchmarkPricePerKg || 0);
    const rateTier = (offer: ReplacementOffer) =>
      offer.pricePerKg < benchmark ? 0 : offer.pricePerKg === benchmark ? 1 : 2;
    return [...replacementOffers].sort((a, b) => {
      if (a.eligible !== b.eligible) return a.eligible ? -1 : 1;
      if (replacementRankingMode === "quantity") {
        return b.availableQuantityKg - a.availableQuantityKg
          || a.pricePerKg - b.pricePerKg
          || a.farmerName.localeCompare(b.farmerName);
      }
      if (replacementRankingMode === "rate") {
        return rateTier(a) - rateTier(b)
          || a.pricePerKg - b.pricePerKg
          || b.assignableQuantityKg - a.assignableQuantityKg
          || a.farmerName.localeCompare(b.farmerName);
      }
      return rateTier(a) - rateTier(b)
        || b.assignableQuantityKg - a.assignableQuantityKg
        || a.pricePerKg - b.pricePerKg
        || a.farmerName.localeCompare(b.farmerName);
    });
  }, [replacementOffers, replacementRankingMode, replacementMeta?.benchmarkPricePerKg]);

  const generateDueMutation = useMutation({
    mutationFn: () => api.post("/b2b/contracts/generate-due-orders", {}),
    onSuccess: (res: any) => {
      queryClient.invalidateQueries({ queryKey: ["businessContracts"] });
      const count = Number(res?.data?.count ?? res?.data?.data?.count ?? 0);
      toast.success(count ? `Generated ${count} scheduled B2B order(s).` : "No scheduled deliveries are due right now.");
    },
    onError: (err: any) => toast.error(err?.message || "Could not generate scheduled orders"),
  });

  const resolveShortageMutation = useMutation({
    mutationFn: ({ id, payload }: { id: string; payload: Record<string, unknown> }) =>
      api.post(`/b2b/contracts/${id}/delivery-resolution`, payload),
    onSuccess: (res: any) => {
      queryClient.invalidateQueries({ queryKey: ["businessContracts"] });
      setReplacementPanelContractId(null);
      setReplacementPanelDate(null);
      setReplacementOffers([]);
      setReplacementMeta(null);
      toast.success(res?.data?.message || "Delivery shortage resolution saved.");
    },
    onError: (err: any) => toast.error(err?.message || "Could not resolve delivery shortage"),
  });

  const requestReplacementSourcingMutation = useMutation({
    mutationFn: ({ contractId, scheduledDate }: { contractId: string; scheduledDate: string }) =>
      api.post(`/b2b/contracts/${contractId}/replacement-sourcing`, { scheduledDate }),
    onSuccess: async (res: any, variables) => {
      await queryClient.invalidateQueries({ queryKey: ["businessContracts"] });
      const payload = res?.data?.data ?? res?.data ?? res;
      const rfqId = String(payload?.rfqId || "");
      if (!payload?.replacementSourcingOpen || !rfqId) {
        toast.error("The replacement request was saved but the originating RFQ ID was not returned. Refresh the contract and retry.");
        return;
      }
      // Send the user directly to the exact awarded RFQ, with its quote panel
      // expanded in replacement-only mode. No generic RFQ list handoff.
      window.location.assign(
        `/business/rfqs?rfqId=${encodeURIComponent(rfqId)}&replacementContractId=${encodeURIComponent(variables.contractId)}&scheduledDate=${encodeURIComponent(variables.scheduledDate)}`,
      );
    },
    onError: (err: any) => toast.error(err?.message || "Could not open replacement sourcing for this delivery"),
  });

  const requestedReplacementContractId = requestedReplacementRoute?.contractId;
  const requestedReplacementDate = requestedReplacementRoute?.scheduledDate;
  useEffect(() => {
    if (!requestedReplacementContractId || !requestedReplacementDate || apiContracts.length === 0) return;
    const key = `${requestedReplacementContractId}:${requestedReplacementDate}`;
    if (autoOpenedReplacementKey.current === key) return;
    const matching = apiContracts.find((item: any) => String(item._id || item.id) === requestedReplacementContractId);
    if (!matching) {
      toast.error("The requested shortage contract could not be found. Refresh the contracts list.");
      autoOpenedReplacementKey.current = key;
      return;
    }
    autoOpenedReplacementKey.current = key;
    void loadReplacementOffers({ ...matching, id: String(matching._id || matching.id) }, requestedReplacementDate);
  }, [requestedReplacementContractId, requestedReplacementDate, apiContracts]);

  const contracts: Contract[] = apiContracts.map((c: any) => ({ ...c, id: c._id || c.id }));
  const isAttention = (c: Contract) => c.deliveryHistory?.some((d) => ["shortage", "backup_required", "partial_approved", "replacement_assigned"].includes(String(d.status || "").toLowerCase())) || ["shortage", "backup_required", "partial_approved"].includes(String(c.latestDeliveryStatus || "").toLowerCase());
  const activeContracts = contracts.filter((c) => c.status === "active");
  const monthlyQuantity = (c: Contract) => {
    const qty = Number(c.quantityPerDeliveryKg ?? c.quantityPerMonthKg ?? 0);
    const frequency = String(c.frequency || "monthly").toLowerCase();
    const interval = Math.max(1, Number(c.recurrenceInterval || 1));
    if (frequency === "daily") return qty * 30 / interval;
    if (frequency === "weekly") return qty * 4.33 / interval;
    return qty / interval;
  };
  const monthlyTotal = activeContracts.reduce((sum, c) => sum + monthlyQuantity(c), 0);
  const committedMonthly = activeContracts.reduce((sum, c) => sum + monthlyQuantity(c) * Number(c.pricePerKg || 0), 0);
  const allOrders = contracts.flatMap((c) => c.linkedOrders || []);
  const todayKey = new Date().toISOString().slice(0, 10);
  const ordersDueToday = allOrders.filter((o) => String(o.scheduledDeliveryDate || "").slice(0, 10) === todayKey && !["delivered", "completed", "cancelled"].includes(String(o.status || "").toLowerCase())).length;
  const inDeliveryCount = allOrders.filter((o) => ["in_transit", "dispatched", "out_for_delivery", "delivery_in_transit"].includes(String(o.status || "").toLowerCase())).length;
  const attentionCount = contracts.filter(isAttention).length;
  const products = Array.from(new Set(contracts.map((c) => c.cropName).filter(Boolean)));
  const farmers = Array.from(new Set(contracts.map((c) => c.farmerName).filter(Boolean)));
  const filteredContracts = contracts.filter((c) => {
    const searchable = [c.contractNumber, c.cropName, c.farmerName, ...(c.linkedOrders || []).map((o) => o.orderNumber || o.id)].join(" ").toLowerCase();
    if (contractSearch.trim() && !searchable.includes(contractSearch.trim().toLowerCase())) return false;
    if (productFilter !== "all" && c.cropName !== productFilter) return false;
    if (farmerFilter !== "all" && c.farmerName !== farmerFilter) return false;
    if (statusFilter !== "all" && c.status !== statusFilter) return false;
    if (contractStatusTab === "active" && c.status !== "active") return false;
    if (contractStatusTab === "attention" && !isAttention(c)) return false;
    if (contractStatusTab === "completed" && c.status !== "completed") return false;
    if (periodFilter === "current" && c.endDate && new Date(c.endDate).getTime() < Date.now()) return false;
    if (periodFilter === "expired" && (!c.endDate || new Date(c.endDate).getTime() >= Date.now())) return false;
    return true;
  });

  return (
    <div className="space-y-6">
      <div className="business-page-header flex flex-wrap items-center justify-between gap-3">
        <div><h1 className="text-2xl font-bold tracking-tight text-slate-900">Supply Contracts</h1><p className="mt-1 text-sm text-slate-500">Manage recurring supply agreements, view generated orders, deliveries and resolve shortfalls.</p></div>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" className="border-emerald-600 text-emerald-800" disabled={generateDueMutation.isPending} onClick={() => generateDueMutation.mutate()}>{generateDueMutation.isPending ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <CalendarDays className="mr-2 h-4 w-4" />}Generate Due Orders</Button>
          <Button className="bg-emerald-700 hover:bg-emerald-800" onClick={() => window.location.assign("/business/rfqs/new?recurring=1")}><Plus className="mr-2 h-4 w-4" /> Create Recurring RFQ</Button>
        </div>
      </div>
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
        <Card className="border-emerald-100 bg-emerald-50"><CardContent className="flex items-center gap-3 p-3"><FileSignature className="h-7 w-7 text-emerald-700"/><div><p className="text-xs text-emerald-800">Active Contracts</p><p className="text-2xl font-bold">{activeContracts.length}</p></div></CardContent></Card>
        <Card className="border-blue-100 bg-blue-50"><CardContent className="flex items-center gap-3 p-3"><CalendarDays className="h-7 w-7 text-blue-700"/><div><p className="text-xs text-blue-800">Orders Due Today</p><p className="text-2xl font-bold">{ordersDueToday}</p></div></CardContent></Card>
        <Card className="border-green-100 bg-green-50"><CardContent className="flex items-center gap-3 p-3"><Truck className="h-7 w-7 text-green-700"/><div><p className="text-xs text-green-800">In Delivery</p><p className="text-2xl font-bold">{inDeliveryCount}</p></div></CardContent></Card>
        <Card className="border-amber-200 bg-amber-50"><CardContent className="flex items-center gap-3 p-3"><AlertTriangle className="h-7 w-7 text-amber-700"/><div><p className="text-xs text-amber-900">Needs Attention</p><p className="text-2xl font-bold">{attentionCount}</p></div></CardContent></Card>
        <Card className="border-emerald-100 bg-emerald-50"><CardContent className="flex items-center gap-3 p-3"><Package className="h-7 w-7 text-emerald-700"/><div><p className="text-xs text-emerald-800">Committed (Month)</p><p className="text-2xl font-bold">{Number(monthlyTotal.toFixed(1))} kg</p><p className="text-[10px] text-slate-500">{formatPrice(committedMonthly)} estimated spend</p></div></CardContent></Card>
      </div>
      <div className="flex flex-wrap items-center gap-1 border-b border-slate-200 pb-2">
        {([["all","All Contracts (" + contracts.length + ")"],["active","Active (" + activeContracts.length + ")"],["attention","Needs Attention (" + attentionCount + ")"],["completed","Completed (" + contracts.filter((c) => c.status === "completed").length + ")"]] as const).map(([key,label]) => <button key={key} onClick={() => setContractStatusTab(key)} className={"rounded-t-lg px-4 py-2 text-sm font-semibold " + (contractStatusTab === key ? "border-b-[3px] border-emerald-600 bg-emerald-50 text-emerald-800" : "text-slate-600 hover:bg-slate-50")}>{label}</button>)}
      </div>
      <div className="grid gap-2 rounded-xl border border-slate-200 bg-white p-3 md:grid-cols-12">
        <div className="relative md:col-span-4"><Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400"/><input value={contractSearch} onChange={(e) => setContractSearch(e.target.value)} placeholder="Search contract ID, order ID, product, farmer..." className="h-10 w-full rounded-md border border-slate-300 pl-9 pr-3 text-sm outline-none focus:border-emerald-600"/></div>
        <select value={productFilter} onChange={(e) => setProductFilter(e.target.value)} className="h-10 rounded-md border border-slate-300 bg-white px-3 text-sm md:col-span-2"><option value="all">Product: All</option>{products.map((p) => <option key={p} value={p}>{p}</option>)}</select>
        <select value={farmerFilter} onChange={(e) => setFarmerFilter(e.target.value)} className="h-10 rounded-md border border-slate-300 bg-white px-3 text-sm md:col-span-2"><option value="all">Farmer: All</option>{farmers.map((f) => <option key={f} value={f}>{f}</option>)}</select>
        <select value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)} className="h-10 rounded-md border border-slate-300 bg-white px-3 text-sm md:col-span-1"><option value="all">Status: All</option>{["active","pending","paused","completed","cancelled"].map((v) => <option key={v} value={v}>{v}</option>)}</select>
        <select value={periodFilter} onChange={(e) => setPeriodFilter(e.target.value)} className="h-10 rounded-md border border-slate-300 bg-white px-3 text-sm md:col-span-2"><option value="all">Contract Period</option><option value="current">Current</option><option value="expired">Expired</option></select>
        <Button variant="outline" className="h-10 md:col-span-1" onClick={() => {setContractSearch("");setProductFilter("all");setFarmerFilter("all");setStatusFilter("all");setPeriodFilter("all");setContractStatusTab("all");}}><RefreshCw className="mr-1 h-4 w-4"/>Reset</Button>
      </div>

      {isLoading ? (
        <div className="flex justify-center py-16">
          <Loader2 className="h-8 w-8 animate-spin text-primary" />
        </div>
      ) : contracts.length === 0 ? (
        <Card>
          <CardContent className="flex flex-col items-center py-16 text-center">
            <FileSignature className="h-10 w-10 text-gray-300" />
            <p className="mt-3 text-sm text-slate-500">No contracts yet. Create one to lock in supply for months ahead.</p>
          </CardContent>
        </Card>
      ) : filteredContracts.length === 0 ? (
        <Card><CardContent className="py-12 text-center text-sm text-slate-500">No contracts match these filters. Reset filters to see all contracts.</CardContent></Card>
      ) : (
        <div className="space-y-3">
          {filteredContracts.map((c) => {
            const orders = c.linkedOrders || [];
            const frequency = String(c.frequency || "monthly").toLowerCase();
            const interval = Math.max(1, Number(c.recurrenceInterval || 1));
            const perDelivery = Number(c.quantityPerDeliveryKg ?? c.quantityPerMonthKg ?? 0);
            const committed = frequency === "daily" ? perDelivery * 30 / interval : frequency === "weekly" ? perDelivery * 4.33 / interval : perDelivery / interval;
            const monthKey = new Date().toISOString().slice(0, 7);
            const delivered = orders.filter((order) => String(order.scheduledDeliveryDate || "").slice(0, 7) === monthKey).reduce((sum, order) => sum + Number(order.deliveredQuantityKg || 0), 0);
            const remaining = Math.max(0, committed - delivered);
            const progress = committed > 0 ? Math.min(100, Math.round(delivered / committed * 100)) : 0;
            const area = [c.deliveryDistrict, c.deliveryCity].filter(Boolean).join(", ") || "Delivery area not recorded";
            return (
            <Card key={c.id} className="overflow-hidden border border-emerald-200 shadow-sm">
              <CardContent className="p-0">
                <div className="flex flex-wrap items-center gap-3 p-4">
                  <div className="flex h-12 w-12 shrink-0 items-center justify-center overflow-hidden rounded-xl border border-emerald-100 bg-emerald-50">
                    {c.productImage ? (
                      <img src={c.productImage} alt={c.cropName || "Product"} loading="lazy" className="h-full w-full object-cover" onError={(event) => { event.currentTarget.style.display = "none"; const fallback = event.currentTarget.nextElementSibling as HTMLElement | null; if (fallback) fallback.style.display = "flex"; }} />
                    ) : null}
                    <div className={c.productImage ? "hidden h-full w-full items-center justify-center text-2xl" : "flex h-full w-full items-center justify-center text-2xl"} aria-label="Product image unavailable">🥬</div>
                  </div>
                  <div className="min-w-[150px] flex-1">
                    <div className="flex flex-wrap items-center gap-2"><span className="text-base font-bold text-slate-900">{c.contractNumber}</span><Badge variant="outline">{c.cropName}</Badge>{c.status === "active" && <Badge variant="success">Active</Badge>}{c.status === "pending" && <Badge variant="warning">Awaiting farmer</Badge>}{c.status === "completed" && <Badge variant="secondary">Completed</Badge>}{c.status === "paused" && <Badge variant="warning">Paused</Badge>}</div>
                    <p className="text-sm font-semibold text-slate-700">{c.cropName}</p>
                  </div>
                  <div className="hidden min-w-[130px] items-center gap-2 lg:flex"><Users className="h-4 w-4 text-slate-400"/><div><p className="text-[10px] text-slate-400">Supplier / Farmer</p><p className="text-sm font-semibold">{c.farmerName}</p></div></div>
                  <div className="hidden min-w-[130px] items-center gap-2 lg:flex"><MapPin className="h-4 w-4 text-slate-400"/><div><p className="text-[10px] text-slate-400">Delivery Area</p><p className="text-sm font-semibold">{area}</p></div></div>
                  <div className="hidden min-w-[110px] items-center gap-2 lg:flex"><Truck className="h-4 w-4 text-slate-400"/><div><p className="text-[10px] text-slate-400">Recurring Schedule</p><p className="text-sm font-semibold capitalize">{c.frequency || "Daily"}</p></div></div>
                  <div className="flex items-center gap-2 rounded-lg bg-slate-50 px-3 py-2"><CalendarDays className="h-4 w-4 text-slate-500"/><div><p className="text-[10px] text-slate-500">Start Date</p><p className="text-xs font-semibold">{c.startDate ? new Date(c.startDate).toLocaleDateString("en-IN",{day:"2-digit",month:"short",year:"numeric"}) : "—"}</p></div></div>
                  <div className="flex items-center gap-2 rounded-lg bg-emerald-50 px-3 py-2"><CalendarDays className="h-4 w-4 text-emerald-700"/><div><p className="text-[10px] text-slate-500">End Date</p><p className="text-xs font-semibold">{c.endDate ? new Date(c.endDate).toLocaleDateString("en-IN",{day:"2-digit",month:"short",year:"numeric"}) : "Not set"}</p></div></div>
                </div>
                <div className="grid gap-2 border-y border-emerald-100 bg-emerald-50/70 sm:grid-cols-2 lg:grid-cols-6">
                  <div className="flex items-center gap-2 p-3"><BarChart3 className="h-5 w-5 text-emerald-700"/><span className="text-sm font-bold">Contract Summary</span></div>
                  <div className="border-t border-emerald-100 p-3 lg:border-l lg:border-t-0"><p className="text-[10px] text-slate-500">Rate</p><p className="text-sm font-bold">₹{Number(c.pricePerKg || 0)} / kg</p></div>
                  <div className="border-t border-emerald-100 p-3 lg:border-l lg:border-t-0"><p className="text-[10px] text-slate-500">Committed Qty</p><p className="text-sm font-bold">{committed} kg</p></div>
                  <div className="border-t border-emerald-100 p-3 lg:border-l lg:border-t-0"><p className="text-[10px] text-slate-500">Delivered Qty</p><p className="text-sm font-bold text-emerald-800">{delivered} kg</p></div>
                  <div className="border-t border-emerald-100 p-3 lg:border-l lg:border-t-0"><p className="text-[10px] text-slate-500">Remaining Qty</p><p className="text-sm font-bold">{remaining} kg</p></div>
                  <div className="border-t border-emerald-100 p-3 lg:border-l lg:border-t-0"><div className="flex justify-between text-xs"><span>Progress</span><b>{progress}%</b></div><div className="mt-2 h-2.5 overflow-hidden rounded-full bg-slate-200"><div className="h-full rounded-full bg-emerald-600" style={{width: progress + "%"}}/></div></div>
                </div>
                <div className="flex flex-wrap gap-2 border-b border-slate-200 bg-white px-4 pt-3">
                  {([
                    ["orders", <Truck key="orders-icon" className="h-4 w-4"/>, `Linked Orders (${orders.length})`],
                    ["deliveries", <CalendarDays key="deliveries-icon" className="h-4 w-4"/>, "Daily Deliveries"],
                    ["shortfall", <ArrowLeftRight key="shortfall-icon" className="h-4 w-4"/>, "Shortfall & Replacement"],
                    ["details", <FileSignature key="details-icon" className="h-4 w-4"/>, "Contract Details"],
                  ] as const).map(([tab, icon, label]) => <button key={tab} onClick={() => setActiveContractTab(tab)} className={`inline-flex items-center gap-2 rounded-t-md px-3 py-2 text-xs font-semibold ${activeContractTab === tab ? "border-b-[3px] border-emerald-600 bg-emerald-50 text-emerald-800" : "text-slate-500 hover:bg-slate-50"}`}>{icon}{label}</button>)}
                </div>
                <div className="px-4 pb-4">
                {activeContractTab === "details" && <>
                <div className="mt-3 grid w-full gap-3 rounded-lg border border-emerald-100 bg-emerald-50/60 p-3 sm:grid-cols-2">
                  <div className="flex items-center gap-3 rounded-md bg-white p-3">
                    <CalendarRange className="h-5 w-5 shrink-0 text-emerald-700"/>
                    <div><p className="text-xs font-medium text-slate-500">Recurring start date</p><p className="text-sm font-semibold text-slate-900">{c.startDate ? new Date(c.startDate).toLocaleDateString("en-IN", {day:"2-digit",month:"short",year:"numeric"}) : "Not recorded"}</p></div>
                  </div>
                  <div className="flex items-center gap-3 rounded-md bg-white p-3">
                    <CalendarRange className="h-5 w-5 shrink-0 text-emerald-700"/>
                    <div><p className="text-xs font-medium text-slate-500">Recurring end date</p><p className="text-sm font-semibold text-slate-900">{c.endDate ? new Date(c.endDate).toLocaleDateString("en-IN", {day:"2-digit",month:"short",year:"numeric"}) : "End date not recorded"}</p></div>
                    {!c.endDate && <Badge variant="warning">Check contract</Badge>}
                  </div>
                  <div className="sm:col-span-2 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-600">
                    <span>Contract period: {c.startDate ? new Date(c.startDate).toLocaleDateString("en-IN") : "—"} to {c.endDate ? new Date(c.endDate).toLocaleDateString("en-IN") : "Not set"}</span>
                    <span>Schedule: {c.frequency || "monthly"}{Number(c.recurrenceInterval || 1) > 1 ? ` · every ${c.recurrenceInterval}` : ""}</span>
                  </div>
                </div>
                </>}
                {activeContractTab === "orders" && <>
                <div className="mt-3 w-full overflow-hidden rounded-lg border border-slate-200 bg-white">
                  <div className="flex flex-wrap items-center justify-between gap-2 border-b bg-slate-50 px-3 py-2">
                    <div><p className="text-sm font-semibold text-slate-900">Linked orders</p><p className="text-xs text-slate-500">Actual B2B orders generated from this recurring contract</p></div>
                    <Badge variant="outline">{c.linkedOrders?.length || 0} order{(c.linkedOrders?.length || 0) === 1 ? "" : "s"}</Badge>
                  </div>
                  {c.linkedOrders && c.linkedOrders.length > 0 ? (
                    <div className="overflow-x-auto"><table className="w-full min-w-[760px] text-left text-xs">
                      <thead className="bg-slate-50 text-slate-500"><tr><th className="px-3 py-2">Order ID</th><th className="px-3 py-2">Scheduled Date</th><th className="px-3 py-2">Product</th><th className="px-3 py-2">Required Qty</th><th className="px-3 py-2">Confirmed Qty</th><th className="px-3 py-2">Packed Qty</th><th className="px-3 py-2">Status</th><th className="px-3 py-2">Action</th></tr></thead>
                      <tbody>{c.linkedOrders.map((order) => <tr key={order.id} className="border-t">
                        <td className="px-3 py-2 font-semibold text-blue-700">{order.orderNumber || order.id}</td>
                        <td className="px-3 py-2">{order.scheduledDeliveryDate ? new Date(String(order.scheduledDeliveryDate).slice(0,10) + "T00:00:00").toLocaleDateString("en-IN") : "—"}</td>
                        <td className="px-3 py-2">
                          <div className="flex min-w-[150px] items-center gap-2">
                            <div className="h-10 w-10 shrink-0 overflow-hidden rounded-lg border border-slate-200 bg-emerald-50">
                              {order.productImage ? (
                                <>
                                  <img src={order.productImage} alt={order.productName || c.cropName || "Product"} loading="lazy" className="h-full w-full object-cover" onError={(event) => { event.currentTarget.style.display = "none"; const fallback = event.currentTarget.nextElementSibling as HTMLElement | null; if (fallback) fallback.style.display = "flex"; }} />
                                  <div className="hidden h-full w-full items-center justify-center text-lg" aria-label="Product image unavailable">🥬</div>
                                </>
                              ) : (
                                <div className="flex h-full w-full items-center justify-center text-lg" aria-label="Product image unavailable">🥬</div>
                              )}
                            </div>
                            <span className="font-medium text-slate-800">{order.productName || c.cropName}</span>
                          </div>
                        </td>
                        <td className="px-3 py-2">{Number(order.quantityKg || 0)} kg</td>
                        <td className="px-3 py-2">{Number(order.confirmedQuantityKg ?? order.quantityKg ?? 0)} kg</td>
                        <td className="px-3 py-2">{Number(order.packedQuantityKg ?? 0)} kg</td>
                        <td className="px-3 py-2"><Badge variant={["delivered","completed"].includes(String(order.status || "").toLowerCase()) ? "success" : ["cancelled"].includes(String(order.status || "").toLowerCase()) ? "destructive" : ["shortage","partial_approved","replacement_assigned"].includes(String(order.status || "").toLowerCase()) ? "warning" : "secondary"}>{String(order.status || "unknown").replace(/_/g," ")}</Badge>{order.isReplacementSupply && <span className="ml-1 text-amber-700">Replacement</span>}</td>
                        <td className="px-3 py-2"><Button size="sm" variant="outline" onClick={() => window.location.assign(`/business/orders?orderId=${encodeURIComponent(order.id)}&orderNumber=${encodeURIComponent(order.orderNumber || order.id)}`)}><Eye className="mr-1 h-3 w-3"/>View</Button></td>
                      </tr>)}</tbody>
                    </table></div>
                  ) : <p className="px-3 py-4 text-xs text-slate-500">No scheduled orders have been generated for this contract yet. Farmer confirmation and packed stock are required before order generation.</p>}
                </div>
                </>}
                {(activeContractTab === "deliveries" || activeContractTab === "shortfall") && <>
                {c.deliveryHistory && c.deliveryHistory.length > 0 && (
                  <div className="mt-3 w-full rounded-lg border border-slate-200 bg-slate-50 p-3">
                    <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <p className="font-semibold text-slate-900">Daily supply updates</p>
                        <p className="text-xs text-slate-500">Each scheduled delivery is tracked separately. Availability confirmation is not the same as warehouse receipt or business delivery.</p>
                      </div>
                      <Badge variant="outline">{c.deliveryHistory.length} recorded update{c.deliveryHistory.length === 1 ? "" : "s"}</Badge>
                    </div>
                    <div className="space-y-2">
                      {c.deliveryHistory.map((delivery, index) => {
                        const required = Number(delivery.requestedQuantityKg || c.quantityPerDeliveryKg || 0);
                        const available = Number(delivery.availableQuantityKg || 0);
                        const packed = Number(delivery.packedQuantityKg || 0);
                        const deliveryStatus = String(delivery.status || "awaiting_confirmation").toLowerCase();
                        const resolution = String(delivery.resolution || "").toLowerCase();
                        const hasApprovedSplit = delivery.approvedQuantityKg != null && ["partial", "replacement_supplier"].includes(resolution);
                        const originalContribution = hasApprovedSplit
                          ? Math.min(available, packed, Number(delivery.approvedQuantityKg || 0))
                          : Math.min(available, packed);
                        const shortage = ["shortage", "partial_approved", "backup_required", "replacement_assigned"].includes(deliveryStatus)
                          ? Math.max(0, required - originalContribution)
                          : 0;
                        const state = deliveryStatus.replace(/_/g, " ");
                        const isShort = ["shortage", "backup_required", "at risk", "rescheduled", "partial_approved"].includes(deliveryStatus);
                        return (
                          <div key={delivery.scheduledDate || index} className="rounded-md border border-slate-200 bg-white p-3">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <p className="font-medium text-slate-800">{delivery.scheduledDate ? new Date(delivery.scheduledDate + "T00:00:00").toLocaleDateString("en-IN", { dateStyle: "medium" }) : "Scheduled delivery"}</p>
                              <Badge variant={isShort ? "destructive" : delivery.status === "confirmed" ? "success" : "secondary"}>{state}</Badge>
                            </div>
                            <div className="mt-2 grid gap-2 text-sm sm:grid-cols-3">
                              <p><span className="text-slate-500">Required:</span> {required} kg</p>
                              <p><span className="text-slate-500">Available:</span> {available} kg</p>
                              <p><span className="text-slate-500">Packed:</span> {packed} kg</p>
                            </div>
                            {shortage > 0 && <p className="mt-2 text-sm font-medium text-red-700">{deliveryStatus === "replacement_assigned" ? "Original farmer shortfall (replacement assigned)" : "Shortage"}: {shortage} kg</p>}
                            {delivery.notes && <p className="mt-1 text-sm text-slate-600">Farmer note: {delivery.notes}</p>}
                            {delivery.resolution && <p className="mt-1 text-sm text-blue-700">Business resolution: {delivery.resolution.replace(/_/g, " ")}{delivery.resolutionNotes ? " — " + delivery.resolutionNotes : ""}</p>}
                            {delivery.replacementOrderId && (
                              <p className="mt-1 text-sm font-medium text-indigo-700">
                                Replacement order: {delivery.replacementOrderNumber || delivery.replacementOrderId}
                                {delivery.replacementQuantityKg != null ? ` · ${delivery.replacementQuantityKg} kg` : ""}
                                {delivery.replacementOrderStatus ? ` · Status: ${delivery.replacementOrderStatus.replace(/_/g, " ")}` : " · Status unavailable"}
                              </p>
                            )}
                            {["shortage", "backup_required", "partial_approved"].includes(deliveryStatus) && (
                              <div className="mt-3 flex flex-wrap gap-2">
                                <Button size="sm" variant="outline" disabled={resolveShortageMutation.isPending} onClick={() => {
                                  const raw = window.prompt(`How many kg should be approved for the delivery on ${delivery.scheduledDate}?`);
                                  if (raw === null) return;
                                  const quantity = Number(raw);
                                  if (!Number.isFinite(quantity) || quantity <= 0) {
                                    toast.error("Enter a valid quantity greater than zero.");
                                    return;
                                  }
                                  resolveShortageMutation.mutate({
                                    id: c.id,
                                    payload: {
                                      action: "partial",
                                      scheduledDate: delivery.scheduledDate,
                                      approvedQuantityKg: quantity,
                                      notes: "Business approved partial supply",
                                    },
                                  });
                                }}>Approve partial supply</Button>
                                <Button size="sm" variant="outline" disabled={resolveShortageMutation.isPending} onClick={() => {
                                  const raw = window.prompt("Enter the new delivery date (YYYY-MM-DD):");
                                  if (!raw) return;
                                  if (!/^\d{4}-\d{2}-\d{2}$/.test(raw) || Number.isNaN(Date.parse(raw))) {
                                    toast.error("Use date format YYYY-MM-DD.");
                                    return;
                                  }
                                  resolveShortageMutation.mutate({
                                    id: c.id,
                                    payload: {
                                      action: "reschedule",
                                      scheduledDate: delivery.scheduledDate,
                                      newDeliveryDate: raw + "T09:00:00",
                                      notes: "Business approved rescheduling",
                                    },
                                  });
                                }}>Reschedule delivery</Button>
                                <Button size="sm" disabled={replacementLoading || resolveShortageMutation.isPending} onClick={() => {
                                  if (replacementPanelContractId === c.id && replacementPanelDate === delivery.scheduledDate) {
                                    setReplacementPanelContractId(null);
                                    setReplacementPanelDate(null);
                                    setReplacementOffers([]);
                                    setReplacementMeta(null);
                                  } else {
                                    loadReplacementOffers(c, delivery.scheduledDate);
                                  }
                                }}>
                                  {replacementLoading && replacementPanelDate === delivery.scheduledDate ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <Users className="mr-1 h-4 w-4" />}
                                  {replacementPanelContractId === c.id && replacementPanelDate === delivery.scheduledDate ? "Close replacement quotes" : "Find replacement farmer"}
                                </Button>
                              </div>
                            )}
                            {delivery.confirmedAt && <p className="mt-1 text-xs text-slate-400">Updated {new Date(delivery.confirmedAt).toLocaleString("en-IN")}</p>}
                          </div>
                        );
                      })}
                    </div>
                  </div>
                )}
                </>}
                {activeContractTab === "shortfall" && <>
                {["shortage", "backup_required", "partial_approved"].includes(String(c.latestDeliveryStatus || "").toLowerCase())
                  && !c.deliveryHistory?.some((delivery) => delivery.scheduledDate === c.latestDeliveryDate
                    && ["shortage", "backup_required", "partial_approved"].includes(String(delivery.status || "").toLowerCase()))
                  && (
                  <div className="mt-3 w-full rounded-lg border border-amber-300 bg-amber-50 p-3">
                    <p className="mb-2 flex items-center gap-2 text-sm font-semibold text-amber-900">
                      <AlertTriangle className="h-4 w-4" /> Delivery shortage — choose how to proceed
                    </p>
                    <p className="mb-3 text-sm text-amber-800">The farmer reported insufficient stock. Approve a partial delivery, reschedule it, or request backup farmer sourcing.</p>
                    <div className="flex flex-wrap gap-2">
                      <Button size="sm" variant="outline" disabled={resolveShortageMutation.isPending} onClick={() => {
                        const raw = window.prompt("How many kg should be approved for this delivery?");
                        if (raw === null) return;
                        const qty = Number(raw);
                        if (!Number.isFinite(qty) || qty <= 0) { toast.error("Enter a valid quantity greater than zero."); return; }
                        resolveShortageMutation.mutate({ id: c.id, payload: { action: "partial", scheduledDate: c.latestDeliveryDate || (c.nextDeliveryAt ? String(c.nextDeliveryAt).slice(0, 10) : undefined), approvedQuantityKg: qty, notes: "Business approved partial supply" } });
                      }}>Approve partial supply</Button>
                      <Button size="sm" variant="outline" disabled={resolveShortageMutation.isPending} onClick={() => {
                        const raw = window.prompt("Enter the new delivery date (YYYY-MM-DD):");
                        if (!raw) return;
                        if (!/^\d{4}-\d{2}-\d{2}$/.test(raw) || Number.isNaN(Date.parse(raw))) { toast.error("Use date format YYYY-MM-DD."); return; }
                        resolveShortageMutation.mutate({ id: c.id, payload: { action: "reschedule", scheduledDate: c.latestDeliveryDate || (c.nextDeliveryAt ? String(c.nextDeliveryAt).slice(0, 10) : undefined), newDeliveryDate: raw + "T09:00:00", notes: "Business approved rescheduling" } });
                      }}>Reschedule delivery</Button>
                      <Button
                        size="sm"
                        disabled={replacementLoading || resolveShortageMutation.isPending}
                        onClick={() => replacementPanelContractId === c.id && replacementPanelDate === (c.latestDeliveryDate || c.deliveryHistory?.find((delivery) => ["shortage", "backup_required", "partial_approved"].includes(String(delivery.status || "").toLowerCase()))?.scheduledDate)
                          ? (setReplacementPanelContractId(null), setReplacementPanelDate(null), setReplacementOffers([]), setReplacementMeta(null))
                          : loadReplacementOffers(c, c.latestDeliveryDate || c.deliveryHistory?.find((delivery) => ["shortage", "backup_required", "partial_approved"].includes(String(delivery.status || "").toLowerCase()))?.scheduledDate)}
                      >
                        {replacementLoading && replacementPanelContractId === c.id
                          ? <Loader2 className="mr-1 h-4 w-4 animate-spin" />
                          : <Users className="mr-1 h-4 w-4" />}
                        {replacementPanelContractId === c.id ? "Close replacement quotes" : "Replace full delivery with another farmer"}
                      </Button>
                    </div>
                  </div>
                )}
                {replacementPanelContractId === c.id && replacementPanelDate && (
                  <div className="mt-3 w-full rounded-lg border border-slate-200 bg-white p-3">
                    <div className="flex flex-wrap items-start justify-between gap-3">
                      <div>
                        <p className="font-semibold text-slate-900">Replacement Farmer Selection</p>
                        <p className="mt-1 text-xs text-slate-500">
                          {String(c.deliveryHistory?.find((delivery) => delivery.scheduledDate === replacementPanelDate)?.resolution || "").toLowerCase() === "partial"
                            || String(c.deliveryHistory?.find((delivery) => delivery.scheduledDate === replacementPanelDate)?.status || "").toLowerCase() === "partial_approved"
                            ? "Partial delivery was approved. The replacement farmer will receive only the remaining shortage; the original farmer can still pack and deliver the approved quantity."
                            : "Full replacement mode: the selected farmer receives the entire scheduled quantity. The original farmer's order will be cancelled and they will be told not to deliver this date. Future contract dates remain unchanged."}
                          {" "}Live stock is checked from the farmer inventory and revalidated before assignment.
                        </p>
                        {replacementMeta?.replacementSourcingOpen && (
                          <p className="mt-2 rounded-md border border-emerald-200 bg-emerald-50 p-2 text-xs text-emerald-800">
                            Replacement sourcing is open for RFQ {replacementMeta.rfqNumber || replacementMeta.rfqId}. Previously submitted award-declined quotes are included; new quotes for this delivery will appear here after submission.
                          </p>
                        )}
                      </div>
                      <Button size="sm" variant="outline" disabled={replacementLoading} onClick={() => loadReplacementOffers(c)}>
                        {replacementLoading ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : null}
                        Refresh live stock
                      </Button>
                    </div>

                    {replacementMeta && (
                      <div className="mt-3 grid gap-2 rounded-md bg-slate-50 p-3 text-sm sm:grid-cols-4">
                        <p><span className="text-slate-500">Scheduled date:</span> {replacementMeta.scheduledDate || "Not available"}</p>
                        <p><span className="text-slate-500">Original rate:</span> ₹{replacementMeta.benchmarkPricePerKg}/kg</p>
                        <p><span className="text-slate-500">Original quoted quantity:</span> {replacementMeta.benchmarkQuantityKg} kg</p>
                        <p className="font-semibold text-red-700"><span className="font-normal text-slate-500">{replacementMeta.replacementMode === "full" ? "Full quantity replacement farmer must supply:" : "Remaining shortage:"}</span> {replacementMeta.shortageKg} kg</p>
                      </div>
                    )}

                    <div className="mt-3 flex flex-wrap items-center gap-2">
                      <span className="text-sm font-medium text-slate-700">Rank quotes by:</span>
                      <Button size="sm" variant={replacementRankingMode === "rate" ? "default" : "outline"} onClick={() => setReplacementRankingMode("rate")}>Rate</Button>
                      <Button size="sm" variant={replacementRankingMode === "quantity" ? "default" : "outline"} onClick={() => setReplacementRankingMode("quantity")}>Quantity</Button>
                      <Button size="sm" variant={replacementRankingMode === "combined" ? "default" : "outline"} onClick={() => setReplacementRankingMode("combined")}>Rate + Quantity</Button>
                      <span className="text-xs text-slate-500">Eligible farmers appear first in every mode.</span>
                    </div>

                    {!replacementLoading && rankedReplacementOffers.length > 0 && !rankedReplacementOffers.some((offer) => offer.eligible) && (
                      <div className="mt-3 rounded-md border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
                        None of the existing quotes currently covers the {replacementMeta?.replacementMode === "full" ? "full required quantity" : "remaining shortage"} of {replacementMeta?.shortageKg ?? 0} kg using both quoted quantity and live stock. Invite more farmers to submit quotes for this RFQ, then refresh live stock.
                        <div className="mt-2">
                          {replacementMeta?.replacementSourcingOpen && replacementMeta.rfqId ? (
                          <Button size="sm" variant="outline" onClick={() => window.location.assign(`/business/rfqs?rfqId=${encodeURIComponent(replacementMeta.rfqId || "")}&replacementContractId=${encodeURIComponent(c.id)}&scheduledDate=${encodeURIComponent(replacementMeta.scheduledDate)}`)}>
                            <ExternalLink className="mr-1.5 h-4 w-4" /> Open RFQ {replacementMeta.rfqNumber || ""}
                          </Button>
                        ) : (
                          <Button size="sm" variant="outline" disabled={requestReplacementSourcingMutation.isPending} onClick={() => {
                            const date = replacementMeta?.scheduledDate || replacementPanelDate;
                            if (!date) { toast.error("Choose the exact scheduled delivery before requesting replacement quotes."); return; }
                            requestReplacementSourcingMutation.mutate({ contractId: c.id, scheduledDate: date });
                          }}>
                            {requestReplacementSourcingMutation.isPending ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <Users className="mr-1.5 h-4 w-4" />}
                            Request more quotes for this delivery
                          </Button>
                        )}
                        </div>
                      </div>
                    )}

                    {replacementLoading ? (
                      <div className="flex items-center gap-2 py-8 text-sm text-slate-500">
                        <Loader2 className="h-4 w-4 animate-spin" /> Checking current farmer inventory…
                      </div>
                    ) : rankedReplacementOffers.length === 0 ? (
                      <div className="py-5 text-sm text-slate-600">
                        <p>No pending replacement quotes were found for other farmers on this RFQ. Ask additional farmers to quote, then refresh to recheck current stock.</p>
                        {replacementMeta?.replacementSourcingOpen && replacementMeta.rfqId ? (
                          <Button size="sm" variant="outline" onClick={() => window.location.assign(`/business/rfqs?rfqId=${encodeURIComponent(replacementMeta.rfqId || "")}&replacementContractId=${encodeURIComponent(c.id)}&scheduledDate=${encodeURIComponent(replacementMeta.scheduledDate)}`)}>
                            <ExternalLink className="mr-1.5 h-4 w-4" /> Open RFQ {replacementMeta.rfqNumber || ""}
                          </Button>
                        ) : (
                          <Button size="sm" variant="outline" disabled={requestReplacementSourcingMutation.isPending} onClick={() => {
                            const date = replacementMeta?.scheduledDate || replacementPanelDate;
                            if (!date) { toast.error("Choose the exact scheduled delivery before requesting replacement quotes."); return; }
                            requestReplacementSourcingMutation.mutate({ contractId: c.id, scheduledDate: date });
                          }}>
                            {requestReplacementSourcingMutation.isPending ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <Users className="mr-1.5 h-4 w-4" />}
                            Request more quotes for this delivery
                          </Button>
                        )}
                      </div>
                    ) : (
                      <div className="mt-3 space-y-3">
                        {rankedReplacementOffers.map((offer, index) => (
                          <div key={offer.id} className={`rounded-md border p-3 ${offer.eligible ? "border-emerald-200 bg-emerald-50/40" : "border-slate-200 bg-slate-50"}`}>
                            <div className="flex flex-wrap items-start justify-between gap-3">
                              <div className="min-w-0 flex-1">
                                <div className="flex flex-wrap items-center gap-2">
                                  <span className="text-xs font-semibold text-slate-500">#{index + 1}</span>
                                  <p className="font-semibold text-slate-900">{offer.farmerName}</p>
                                   {offer.quoteType === "previously_submitted" && <Badge variant="outline">Previously quoted</Badge>}
                                  <Badge variant={offer.eligible ? "success" : "secondary"}>{offer.eligible ? "Eligible now" : "Not eligible"}</Badge>
                                </div>
                                <div className="mt-2 grid gap-2 text-sm sm:grid-cols-3">
                                  <p><span className="text-slate-500">Quoted rate:</span> ₹{offer.pricePerKg}/kg</p>
                                  <p><span className="text-slate-500">Quantity in quote:</span> {offer.quotedQuantityKg} kg</p>
                                  <p><span className="font-medium text-emerald-700">Live available stock:</span> {offer.availableQuantityKg} kg</p>
                                  <p><span className="text-slate-500">Currently assignable:</span> {offer.assignableQuantityKg} kg</p>
                                  <p className="text-xs text-slate-500">{compareLabel(offer.pricePerKg, Number(replacementMeta?.benchmarkPricePerKg || 0), "Rate")}</p>
                                  <p className="text-xs text-slate-500">{compareLabel(offer.availableQuantityKg, Number(replacementMeta?.benchmarkQuantityKg || 0), "Live stock")}</p>
                                </div>
                                {offer.ineligibleReason && <p className="mt-2 text-sm text-amber-800">{offer.ineligibleReason}</p>}
                                {offer.stockCheckedAt && <p className="mt-1 text-xs text-slate-400">Stock checked: {new Date(offer.stockCheckedAt).toLocaleString("en-IN")}</p>}
                              </div>
                              <Button
                                size="sm"
                                disabled={!offer.eligible || resolveShortageMutation.isPending}
                                onClick={() => {
                                  if (!replacementMeta?.scheduledDate) {
                                    toast.error("Scheduled delivery date is unavailable. Refresh the contract and try again.");
                                    return;
                                  }
                                  resolveShortageMutation.mutate({
                                    id: c.id,
                                    payload: {
                                      action: "assign_replacement",
                                      scheduledDate: replacementMeta.scheduledDate,
                                      replacementOfferId: offer.id,
                                      replacementMode: replacementMeta.replacementMode || "full",
                                      notes: "Business selected a replacement using live stock and quote ranking",
                                    },
                                  });
                                }}
                              >
                                {resolveShortageMutation.isPending ? <Loader2 className="mr-1 h-4 w-4 animate-spin" /> : <CheckCircle2 className="mr-1 h-4 w-4" />}
                                {replacementMeta?.replacementMode === "shortage" ? "Assign farmer for shortage only" : "Replace full delivery"}
                              </Button>
                            </div>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
                </>}
                </div>
              </CardContent>
            </Card>
            );
          })}
        </div>
      )}
    </div>
  );
}
