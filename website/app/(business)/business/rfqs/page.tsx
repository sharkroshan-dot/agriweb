"use client";

import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { FileText, Loader2, Plus, RefreshCw, CheckCircle, Star, ShieldCheck, AlertTriangle, CalendarDays, MapPin, Truck, Bot, ShoppingBag, PackageSearch, Clock } from "lucide-react";
import { api } from "../../../lib/api/client";
import { cn } from "../../../lib/utils";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../../components/ui/card";
import { Button } from "../../../components/ui/button";
import { Input } from "../../../components/ui/input";
import { Badge } from "../../../components/ui/badge";
import { CreateRfqForm } from "../../../components/business/create-rfq-form";
import { AcceptOfferDialog } from "../../../components/business/accept-offer-dialog";
import toast from "react-hot-toast";
import { BusinessPageHeader } from "../../../components/business/business-page-header";

const RFQ_STATUSES = ["", "open", "awarded", "closed", "cancelled"];

function formatRfqDeadline(rfq: any): string | null {
  const raw = rfq.deadline ?? rfq.closesAt ?? rfq.closingAt ?? rfq.closingDate ?? null;
  if (!raw) return null;
  // API timestamps without an offset are legacy UTC values (Mongo strips tzinfo).
  // Explicitly mark them UTC instead of letting the browser parse them as local time.
  const timestamp = typeof raw === "string" && !/(Z|[+-]\d{2}:\d{2})$/i.test(raw.trim())
    ? `${raw.trim().replace(" ", "T")}Z`
    : raw;
  const date = new Date(timestamp);
  if (Number.isNaN(date.getTime())) return null;
  return new Intl.DateTimeFormat("en-IN", {
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: true,
    timeZone: "Asia/Kolkata",
  }).format(date) + " IST";
}

const statusVariant: Record<string, any> = {
  open: "success",
  awarded: "secondary",
  closed: "outline",
  cancelled: "destructive",
};

function AcceptDialog({ offer, rfq, onClose }: { offer: any; rfq: any; onClose: () => void }) {
  return <AcceptOfferDialog offer={offer} rfq={rfq} onClose={onClose} />;
}

export default function BusinessRfqsPage() {
  const queryClient = useQueryClient();
  const [showForm, setShowForm] = useState(false);
  const [expandedRfq, setExpandedRfq] = useState<string | null>(null);
  const [acceptingOffer, setAcceptingOffer] = useState<any>(null);
  const [selectedQuantities, setSelectedQuantities] = useState<Record<string, number>>({});
  const [acceptingSelected, setAcceptingSelected] = useState(false);
  const [batchIdempotencyKey, setBatchIdempotencyKey] = useState("");
  const [offerFilter, setOfferFilter] = useState<"all" | "budget" | "quantity" | "delivery" | "quality">("all");
  const [statusFilter, setStatusFilter] = useState("");
  const [search, setSearch] = useState("");
  const [view, setView] = useState<"one-off" | "recurring">("one-off");
  const [replacementRoute, setReplacementRoute] = useState<{ rfqId: string; contractId: string; scheduledDate: string } | null>(null);
  useEffect(() => {
    // Supply Contracts can deep-link directly into recurring RFQ creation.
    const params = new URLSearchParams(window.location.search);
    if (params.get("create") === "1") {
      setShowForm(true);
      if (params.get("recurring") === "1") setView("recurring");
    }
  }, []);

  useEffect(() => {
    // Parse replacement deep links on the client after hydration.
    const params = new URLSearchParams(window.location.search);
    const rfqId = params.get("rfqId");
    const contractId = params.get("replacementContractId");
    const scheduledDate = params.get("scheduledDate");
    if (rfqId && contractId && scheduledDate) setReplacementRoute({ rfqId, contractId, scheduledDate });
  }, []);
  const requestedRfqId = replacementRoute?.rfqId ?? null;
  const replacementContractId = replacementRoute?.contractId ?? null;
  const replacementScheduledDate = replacementRoute?.scheduledDate ?? null;
  const replacementContextActive = Boolean(requestedRfqId && replacementContractId && replacementScheduledDate);

  const { data: rfqData, isLoading, isError, error, refetch } = useQuery({
    // Load the complete RFQ list once; status tabs filter it locally so each
    // tab reliably shows only matching orders regardless of backend query behavior.
    queryKey: ["b2b", "rfqs"],
    queryFn: () => api.get("/b2b/rfqs", { params: { status: "" } }),
  });

  const { data: offersData, isFetching: offersLoading } = useQuery({
    queryKey: ["b2b", "rfq", "offers", expandedRfq],
    queryFn: () => api.get(`/b2b/rfqs/${expandedRfq}/offers`),
    enabled: Boolean(expandedRfq),
  });

  const rawRfqs = rfqData?.data?.rfqs ?? rfqData?.rfqs ?? rfqData?.data?.data?.rfqs ?? [];
  const allRfqs = Array.isArray(rawRfqs) ? rawRfqs : [];
  const requestedReplacementRfq = allRfqs.find((rfq: any) => String(rfq.id) === String(requestedRfqId));

  useEffect(() => {
    if (!requestedRfqId || isLoading || allRfqs.length === 0) return;
    const target = allRfqs.find((rfq: any) => String(rfq.id) === String(requestedRfqId));
    if (!target) {
      toast.error("The requested RFQ was not found in your business RFQ list. Return to the supply contract and refresh.");
      return;
    }
    setStatusFilter("");
    setSearch("");
    setView(target.recurring ? "recurring" : "one-off");
    setExpandedRfq(String(target.id));
  }, [requestedRfqId, isLoading, allRfqs]);

  const isReplacementSourcingRfq = (rfq: any) =>
    replacementContextActive
    && String(rfq.id) === String(requestedRfqId)
    && Boolean(rfq.replacementSourcingOpen);

  if (isLoading) {
    return (
      <div className="flex h-40 items-center justify-center">
        <Loader2 className="h-8 w-8 animate-spin text-emerald-600" />
      </div>
    );
  }

  if (isError) {
    return (
      <Card>
        <CardContent className="flex flex-col items-center gap-3 py-10 text-center">
          <AlertTriangle className="h-8 w-8 text-amber-600" />
          <h2 className="font-semibold text-slate-900">Could not load your RFQs</h2>
          <p className="max-w-md text-sm text-slate-500">
            Your RFQ data has not been changed. Check your connection and try again.
            {error instanceof Error && error.message ? ` Details: ${error.message}` : ""}
          </p>
          <Button onClick={() => refetch()}>Try again</Button>
        </CardContent>
      </Card>
    );
  }

  const productLinesOf = (rfq: any) => Array.isArray(rfq.products) && rfq.products.length
    ? rfq.products
    : [{
        productName: rfq.productName,
        quantityKg: rfq.quantityKg,
        quantityPerDeliveryKg: rfq.quantityPerWeekKg,
        totalQuantityKg: rfq.quantityKg ?? rfq.quantityPerWeekKg,
        remainingQuantityKg: rfq.remainingQuantityKg ?? rfq.quantityKg ?? rfq.quantityPerWeekKg,
        qualityGrade: rfq.qualityGrade,
        priceCeilingPerKg: rfq.priceCeilingPerKg,
        budgetMinPerKg: rfq.budgetMinPerKg,
        budgetMaxPerKg: rfq.budgetMaxPerKg,
        productIndex: 0,
      }];

  const productLineForOffer = (rfq: any, offer: any) => {
    const products = productLinesOf(rfq);
    const offerIndex = Number(offer.rfqProductIndex);
    if (Number.isInteger(offerIndex) && offerIndex >= 0 && offerIndex < products.length) return products[offerIndex];
    const name = String(offer.productName || "").trim().toLowerCase();
    return products.find((line: any) => String(line.productName || "").trim().toLowerCase() === name) || products[0];
  };

  const rfqs = allRfqs.filter((r: any) => {
    const matchesStatus =
      !statusFilter || String(r.status || "").toLowerCase() === statusFilter.toLowerCase();
    const needle = search.trim().toLowerCase();
    const matchesSearch =
      !needle
      || String(r.productName || "").toLowerCase().includes(needle)
      || productLinesOf(r).some((line: any) => String(line.productName || "").toLowerCase().includes(needle));
    return matchesStatus && matchesSearch;
  });

  const oneOffRfqs = rfqs.filter((r: any) => !r.recurring);
  const recurringRfqs = rfqs.filter((r: any) => r.recurring);
  const visibleRfqs = view === "one-off" ? oneOffRfqs : recurringRfqs;

  const rankOffers = (rfq: any, offers: any[]) => {
    return offers.map((o: any) => {
      const line = productLineForOffer(rfq, o) || {};
      const productIndex = Number(o.rfqProductIndex ?? line.productIndex ?? 0);
      const requested = Number(line.remainingQuantityKg ?? line.totalQuantityKg ?? line.quantityKg ?? line.quantityPerDeliveryKg ?? rfq.remainingQuantityKg ?? rfq.quantityKg ?? rfq.quantityPerWeekKg ?? 0);
      const budget = Number(line.budgetMaxPerKg ?? line.priceCeilingPerKg ?? rfq.budgetMaxPerKg ?? rfq.priceCeilingPerKg ?? 0);
      const price = Number(o.pricePerKg ?? 0);
      const quantity = Number(o.availableQuantityKg ?? o.minOrderKg ?? 0);
      const rating = Number(o.farmerInfo?.rating ?? 0);
      const withinBudget = budget <= 0 || price <= budget;
      const canCoverRemaining = requested > 0 && quantity >= requested;
      const priceScore = budget > 0 ? Math.max(0, 100 - (price / budget) * 100) : Math.max(0, 100 - price);
      const ratingScore = Math.min(5, Math.max(0, rating)) * 12;
      const verificationScore = o.farmerInfo?.isVerified ? 10 : 0;
      const requestedGrade = String(line.qualityGrade || rfq.qualityGrade || "").trim().toLowerCase();
      const offeredGrade = String(o.qualityGrade || "").trim().toLowerCase();
      const qualityMatches = !requestedGrade || !offeredGrade || requestedGrade === offeredGrade;
      const qualityScore = !requestedGrade ? 5 : (offeredGrade === requestedGrade ? 15 : (offeredGrade ? -15 : 0));
      const quantityScore = requested > 0 ? Math.min(100, (quantity / requested) * 100) * 0.2 : 10;
      const budgetScore = withinBudget ? 15 : -35;
      const score = priceScore * 0.45 + ratingScore + verificationScore + quantityScore + budgetScore + qualityScore;
      return {
        ...o,
        _productIndex: productIndex,
        _productName: line.productName || o.productName || rfq.productName,
        _requestedRemainingQuantity: requested,
        _rankScore: score,
        _withinBudget: withinBudget,
        _canCoverRemaining: canCoverRemaining,
        _qualityMatches: qualityMatches,
      };
    }).sort((a: any, b: any) => {
      if (a.status === "pending" && b.status !== "pending") return -1;
      if (b.status === "pending" && a.status !== "pending") return 1;
      return b._rankScore - a._rankScore;
    });
  };
  const bestOffer = (rfq: any, offers: any[]) => {
    const pending = rankOffers(rfq, offers).filter((o: any) => String(o.status).toLowerCase() === "pending");
    return pending[0] ?? null;
  };

  return (
    <div className="space-y-6">
      <BusinessPageHeader title="Requests for quote" description="Create one-time or recurring procurement requests, review farmer offers and award only when quantity, quality and delivery terms are clear.">
        <Button variant="outline" onClick={() => setShowForm(!showForm)}>
          {showForm ? <RefreshCw className="mr-2 h-4 w-4" /> : <Plus className="mr-2 h-4 w-4" />}
          {showForm ? "Cancel" : "New RFQ"}
        </Button>
      </BusinessPageHeader>

      {replacementContextActive && (
        <Card className="border-amber-300 bg-amber-50">
          <CardContent className="flex flex-wrap items-start justify-between gap-3 p-4">
            <div className="min-w-0 flex-1">
              <p className="font-semibold text-amber-950">Replacement sourcing · {requestedReplacementRfq?.rfqNumber || requestedRfqId}</p>
              <p className="mt-1 text-sm text-amber-900">
                Contract {replacementContractId} · scheduled delivery {replacementScheduledDate}. This awarded recurring RFQ is open only for replacement quote collection; do not accept quotes as a normal RFQ award. Review newly submitted and previously declined quotes, then return to the shortage panel to compare live stock and assign the missing quantity.
              </p>
            </div>
            <Button size="sm" onClick={() => window.location.assign(`/business/contracts?replacementContractId=${encodeURIComponent(replacementContractId || "")}&scheduledDate=${encodeURIComponent(replacementScheduledDate || "")}`)}>
              Return to shortage &amp; assign
            </Button>
          </CardContent>
        </Card>
      )}

      {showForm && <CreateRfqForm initialRecurring={new URLSearchParams(typeof window !== "undefined" ? window.location.search : "").get("recurring") === "1"} onDone={() => setShowForm(false)} /> }

      {/* One-off / Recurring toggle */}
      <div className="flex gap-1 rounded-xl bg-slate-100 p-1">
        <button
          onClick={() => setView("one-off")}
          aria-pressed={view === "one-off"}
          className={cn(
            "flex flex-1 items-center justify-center gap-2 rounded-lg px-4 py-2.5 text-sm font-medium transition",
            view === "one-off"
              ? "bg-emerald-600 text-white shadow-sm"
              : "bg-white text-slate-600 hover:bg-emerald-50 hover:text-emerald-700",
          )}
        >
          <ShoppingBag className="h-4 w-4" />
          One-off Order
          <span className={`rounded-full px-2 py-0.5 text-xs font-medium ${view === "one-off" ? "bg-white/20 text-white" : "bg-slate-200 text-slate-600"}`}>
            {oneOffRfqs.length}
          </span>
        </button>
        <button
          onClick={() => setView("recurring")}
          aria-pressed={view === "recurring"}
          className={cn(
            "flex flex-1 items-center justify-center gap-2 rounded-lg px-4 py-2.5 text-sm font-medium transition",
            view === "recurring"
              ? "bg-emerald-600 text-white shadow-sm"
              : "bg-white text-slate-600 hover:bg-emerald-50 hover:text-emerald-700",
          )}
        >
          <RefreshCw className="h-4 w-4" />
          Recurring Order
          <span className={`rounded-full px-2 py-0.5 text-xs font-medium ${view === "recurring" ? "bg-white/20 text-white" : "bg-slate-200 text-slate-600"}`}>
            {recurringRfqs.length}
          </span>
        </button>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 flex-1 flex-wrap gap-1 rounded-xl bg-slate-100 p-1 sm:flex-nowrap">
          {RFQ_STATUSES.map((s) => (
            <button
              key={s || "all"}
              onClick={() => setStatusFilter(s)}
              aria-pressed={statusFilter === s}
              className={`flex-1 whitespace-nowrap rounded-lg px-3 py-2.5 text-sm font-medium capitalize transition-colors ${
                statusFilter === s
                  ? "bg-emerald-600 text-white shadow-sm"
                  : "bg-white text-slate-600 hover:bg-emerald-50 hover:text-emerald-700"
              }`}
            >
              {s === "" ? "All" : s}
            </button>
          ))}
        </div>
        <Input className="max-w-xs" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="Search products…" />
      </div>

      {rfqs.length === 0 ? (
        <Card>
          <CardContent className="py-10 text-center text-sm text-gray-400">
            No RFQs match. Publish one to start receiving farmer quotes.
          </CardContent>
        </Card>
      ) : visibleRfqs.length === 0 ? (
        <Card>
          <CardContent className="py-10 text-center text-sm text-gray-400">
            No {view} order RFQs match. Publish one to start receiving farmer quotes.
          </CardContent>
        </Card>
      ) : (
        <div className="space-y-3">
          {visibleRfqs.map((r: any) => (
            <div key={r.id} className="space-y-2">
              <Card>
                <CardContent className="space-y-4 p-4 sm:p-5">
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="min-w-0 space-y-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <h3 className="text-lg font-semibold text-slate-900">
                          {productLinesOf(r).length > 1
                            ? productLinesOf(r).map((line: any) => line.productName).filter(Boolean).join(" + ")
                            : (r.productName || "Product request")}
                        </h3>
                        {productLinesOf(r).length > 1 ? <Badge variant="success">{productLinesOf(r).length} products · one RFQ</Badge> : (r.qualityGrade ? <Badge variant="outline">{r.qualityGrade}</Badge> : null)}
                        <Badge variant="outline">{r.recurring ? "Recurring supply" : "One-off order"}</Badge>
                        <Badge variant="outline">{String(r.visibility || "state").replace(/^./, (v: string) => v.toUpperCase())} reach</Badge>
                      </div>
                      <p className="text-xs font-semibold tracking-wide text-emerald-700">
                        B2B RFQ ID: {r.rfqNumber || `RFQ-${String(r.id || "").slice(-8).toUpperCase()}`}
                      </p>
                      <p className="text-sm text-slate-500">
                        {productLinesOf(r).length > 1
                          ? `One RFQ containing ${productLinesOf(r).length} product lines`
                          : r.recurring
                            ? `Regular supply: ${r.quantityPerWeekKg ?? r.quantityKg ?? "—"} kg per week`
                            : `Requested quantity: ${r.quantityKg ?? "—"} kg`}
                      </p>
                      {productLinesOf(r).length > 1 ? (
                        <div className="flex flex-wrap gap-2">
                          {productLinesOf(r).map((line: any, index: number) => (
                            <span key={index} className="rounded-lg border border-emerald-100 bg-emerald-50 px-2.5 py-1 text-xs text-emerald-900">
                              <strong>{line.productName}</strong> · {Number(line.totalQuantityKg ?? line.quantityKg ?? line.quantityPerDeliveryKg ?? 0).toLocaleString("en-IN")} kg
                              {Number(line.remainingQuantityKg ?? line.totalQuantityKg ?? line.quantityKg ?? line.quantityPerDeliveryKg ?? 0) < Number(line.totalQuantityKg ?? line.quantityKg ?? line.quantityPerDeliveryKg ?? 0)
                                ? ` · ${line.remainingQuantityKg} kg remaining`
                                : ""}
                            </span>
                          ))}
                        </div>
                      ) : null}
                    </div>
                    <Badge variant={statusVariant[String(r.status || "").toLowerCase()] || "secondary"}>
                      {({ open: "Open for quotes", awarded: "Awarded", closed: "Closed", cancelled: "Cancelled" } as Record<string, string>)[String(r.status || "").toLowerCase()] || String(r.status || "Unknown")}
                    </Badge>
                    {isReplacementSourcingRfq(r) && <Badge variant="success">Replacement sourcing open</Badge>}
                  </div>

                  <div className="grid gap-3 rounded-xl bg-slate-50 p-3 sm:grid-cols-2 lg:grid-cols-3">
                    <div className="flex items-start gap-2">
                      <PackageSearch className="mt-0.5 h-4 w-4 shrink-0 text-emerald-700" />
                      <div><p className="text-xs text-slate-500">Quantity needed</p><p className="text-sm font-semibold text-slate-800">{r.recurring ? `${r.totalQuantityKg ?? r.quantityPerWeekKg ?? r.quantityKg ?? "—"} kg/week` : `${r.totalQuantityKg ?? r.quantityKg ?? "—"} kg total`}</p></div>
                    </div>
                    <div className="flex items-start gap-2">
                      <MapPin className="mt-0.5 h-4 w-4 shrink-0 text-emerald-700" />
                      <div><p className="text-xs text-slate-500">Delivery location</p><p className="text-sm font-semibold text-slate-800">{[r.deliveryCity, r.deliveryDistrict, r.deliveryState].filter(Boolean).join(", ") || "Not specified"}</p></div>
                    </div>
                    <div className="flex items-start gap-2">
                      <CalendarDays className="mt-0.5 h-4 w-4 shrink-0 text-emerald-700" />
                      <div><p className="text-xs text-slate-500">{r.recurring ? "Supply schedule" : "Required by"}</p><p className="text-sm font-semibold text-slate-800">{r.recurring ? (r.deliveryDays || "Schedule to be confirmed") : (r.requiredDate || "Date not specified")}{!r.recurring && r.deliveryTimeSlot ? ` · ${r.deliveryTimeSlot}` : ""}</p></div>
                    </div>
                    <div className="flex items-start gap-2">
                      <FileText className="mt-0.5 h-4 w-4 shrink-0 text-emerald-700" />
                      <div className="min-w-0 flex-1">
                        <p className="text-xs text-slate-500">Product budgets</p>
                        <div className="mt-1 space-y-1">
                          {productLinesOf(r).map((line: any, index: number) => (
                            <p key={index} className="text-sm font-semibold text-slate-800">
                              {line.productName}: {line.budgetMinPerKg != null && line.budgetMaxPerKg != null
                                ? `₹${line.budgetMinPerKg}–₹${line.budgetMaxPerKg}/kg`
                                : line.priceCeilingPerKg != null ? `Up to ₹${line.priceCeilingPerKg}/kg` : "Budget not specified"}
                              {line.qualityGrade ? <span className="ml-1 text-xs font-normal text-slate-500">· {line.qualityGrade}</span> : null}
                            </p>
                          ))}
                        </div>
                      </div>
                    </div>
                    <div className="flex items-start gap-2">
                      <Bot className="mt-0.5 h-4 w-4 shrink-0 text-emerald-700" />
                      <div><p className="text-xs text-slate-500">Farmer quotes received</p><p className="text-sm font-semibold text-slate-800">{r.offerCount ?? 0} quotes</p></div>
                    </div>
                    <div className="flex items-start gap-2">
                      <Clock className="mt-0.5 h-4 w-4 shrink-0 text-emerald-700" />
                      <div><p className="text-xs text-slate-500">Quote deadline</p><p className="text-sm font-semibold text-slate-800">{formatRfqDeadline(r) || r.closingIn || "No deadline specified"}</p></div>
                    </div>
                    <div className="flex items-start gap-2">
                      <FileText className="mt-0.5 h-4 w-4 shrink-0 text-emerald-700" />
                      <div><p className="text-xs text-slate-500">Published payment terms</p><p className="text-sm font-semibold text-slate-800">{r.paymentTerms ? String(r.paymentTerms).replace(/_/g, " ").replace(/^./, (v: string) => v.toUpperCase()) : "Not selected"}</p></div>
                    </div>
                  </div>

                  {r.notes ? <div className="rounded-lg border border-amber-100 bg-amber-50 px-3 py-2"><p className="text-xs font-medium text-amber-900">Additional requirements</p><p className="mt-1 whitespace-pre-wrap text-sm text-amber-900">{r.notes}</p></div> : null}

                  <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-100 pt-3">
                    <p className="text-xs text-slate-500">{!r.recurring && r.remainingQuantityKg != null ? `${r.remainingQuantityKg} kg still to source` : r.recurring ? "Recurring procurement" : "One-time procurement"}</p>
                    {(String(r.status || "").toLowerCase() === "open" || String(r.status || "").toLowerCase() === "awarded") && (
                      <Button variant="outline" size="sm" onClick={() => setExpandedRfq(expandedRfq === r.id ? null : r.id)}>
                        {expandedRfq === r.id ? "Hide farmer quotes" : `View farmer quotes (${r.offerCount ?? 0})`}
                      </Button>
                    )}
                  </div>
                </CardContent>
              </Card>

              {expandedRfq === r.id && (
                <Card className="border-emerald-200">
                  <CardHeader>
                    <CardTitle className="text-sm">Farmer quotes for this RFQ</CardTitle>
                    <CardDescription>
                      {productLinesOf(r).length > 1
                        ? `This RFQ contains ${productLinesOf(r).length} products. Each product has its own farmer-quote section and quantity balance.`
                        : r.recurring
                          ? "Accepting awards the full recurring supply order."
                          : `Review quotes for ${r.productName} and accept one or more farmers until the requested quantity is covered.`}
                    </CardDescription>
                  </CardHeader>
                  <CardContent className="space-y-3">
                    <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-slate-50 p-3">
                      <div>
                        <p className="text-sm font-semibold text-slate-800">Compare and filter quotes</p>
                        <p className="text-xs text-slate-500">Filter offers before selecting quantities. Missing delivery dates are flagged as unverified.</p>
                      </div>
                      <select aria-label="Filter farmer quotes" value={offerFilter} onChange={(event) => setOfferFilter(event.target.value as "all" | "budget" | "quantity" | "delivery" | "quality")} className="h-9 rounded-md border border-slate-200 bg-white px-3 text-sm">
                        <option value="all">All quotes</option>
                        <option value="budget">Within budget</option>
                        <option value="quantity">Can cover remaining quantity</option>
                        <option value="delivery">Expected by required date</option>
                        {r.qualityGrade ? <option value="quality">Meets requested quality ({r.qualityGrade})</option> : null}
                      </select>
                    </div>
                    {offersLoading ? (
                      <div className="flex justify-center py-4">
                        <Loader2 className="h-6 w-6 animate-spin text-emerald-600" />
                      </div>
                    ) : (
                      <>
                        {!isReplacementSourcingRfq(r) && (offersData?.data?.offers || []).length > 0 && (() => {
                          const pendingOffers = rankOffers(r, offersData?.data?.offers || []).filter((offer: any) => String(offer.status).toLowerCase() === "pending");
                          const selected = pendingOffers.filter((offer: any) => Number(selectedQuantities[offer.id] || 0) > 0);
                          const required = Number(r.totalQuantityKg ?? productLinesOf(r).reduce((sum: number, line: any) => sum + Number(line.totalQuantityKg ?? line.quantityKg ?? line.quantityPerDeliveryKg ?? 0), 0));
                          const remainingBeforeSelection = Number(r.remainingQuantityKg ?? required);
                          const alreadyAccepted = Math.max(0, required - remainingBeforeSelection);
                          const selectedKg = selected.reduce((sum: number, offer: any) => sum + Number(selectedQuantities[offer.id] || 0), 0);
                          const selectedAmount = selected.reduce((sum: number, offer: any) => sum + Number(selectedQuantities[offer.id] || 0) * Number(offer.pricePerKg || 0), 0);
                          return (
                            <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-4 space-y-3">
                              <div className="flex flex-wrap items-start justify-between gap-3">
                                <div>
                                  <h3 className="font-semibold text-emerald-950">Selected orders · procurement summary</h3>
                                  <p className="text-xs text-emerald-800">Select one or more quotes and choose full or partial quantities before confirming.</p>
                                </div>
                                <Badge variant="outline">{selected.length} farmer{selected.length === 1 ? "" : "s"} selected</Badge>
                              </div>
                              <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                                <div className="rounded-lg bg-white p-3"><p className="text-xs text-slate-500">Total required</p><p className="text-lg font-semibold">{required.toLocaleString("en-IN")} kg</p></div>
                                <div className="rounded-lg bg-white p-3"><p className="text-xs text-slate-500">Already accepted</p><p className="text-lg font-semibold">{alreadyAccepted.toLocaleString("en-IN")} kg</p></div>
                                <div className="rounded-lg bg-white p-3"><p className="text-xs text-slate-500">Selected quantity</p><p className="text-lg font-semibold">{selectedKg.toLocaleString("en-IN")} kg</p></div>
                                <div className="rounded-lg bg-white p-3"><p className="text-xs text-slate-500">Remaining after selection</p><p className="text-lg font-semibold">{Math.max(0, remainingBeforeSelection - selectedKg).toLocaleString("en-IN")} kg</p></div>
                              </div>
                              {String(r.paymentTerms || "").toLowerCase() === "advance" ? (
                                <p className="rounded-md border border-amber-200 bg-amber-50 p-3 text-xs text-amber-900">
                                  This RFQ requires an advance. Accept each farmer quote individually so you can review the final order total and enter the agreed advance amount before creating the order.
                                </p>
                              ) : null}
                              <div className="flex flex-wrap items-center justify-between gap-3 border-t border-emerald-200 pt-3">
                                <div><p className="text-xs text-slate-600">Estimated selected amount</p><p className="text-xl font-bold text-emerald-800">₹{selectedAmount.toLocaleString("en-IN", { maximumFractionDigits: 2 })}</p></div>
                                <div className="flex gap-2">
                                  <Button variant="outline" size="sm" disabled={selected.length === 0 || acceptingSelected} onClick={() => setSelectedQuantities({})}>Clear selection</Button>
                                  <Button size="sm" disabled={selected.length === 0 || selectedKg <= 0 || selectedKg > remainingBeforeSelection || acceptingSelected || String(r.paymentTerms || "").toLowerCase() === "advance"} onClick={async () => {
                                    const allocationLines = selected.map((offer: any) => `${offer._productName || offer.productName || r.productName} · ${offer.farmerInfo?.farmName || "Farmer"}: ${selectedQuantities[offer.id]} kg × ₹${offer.pricePerKg}/kg = ₹${(Number(selectedQuantities[offer.id]) * Number(offer.pricePerKg || 0)).toLocaleString("en-IN")}`).join("\\n");
                                    const remainingAfter = Math.max(0, remainingBeforeSelection - selectedKg);
                                    const confirmed = window.confirm(`Review procurement before creating orders\\n\\n${allocationLines}\\n\\nTotal selected: ${selectedKg} kg\\nEstimated subtotal: ₹${selectedAmount.toLocaleString("en-IN")}\\nRemaining after selection: ${remainingAfter} kg\\n\\nCreate one B2B order per selected farmer?`);
                                    if (!confirmed) return;
                                    setAcceptingSelected(true);
                                    let completed = 0;
                                    try {
                                      const idempotencyKey = batchIdempotencyKey || (typeof crypto !== "undefined" && "randomUUID" in crypto ? crypto.randomUUID() : `b2b-${Date.now()}-${Math.random().toString(36).slice(2)}`);
                                      setBatchIdempotencyKey(idempotencyKey);
                                      const batchResponse = await api.post("/b2b/offers/accept-batch", {
                                        items: selected.map((offer: any) => ({ offerId: offer.id, quantityKg: Number(selectedQuantities[offer.id] || 0) })),
                                        idempotencyKey,
                                        deliveryMethod: "dedicated_transport",
                                        paymentMode: String(r.paymentTerms || (r.recurring ? "net_7" : "cod")).toLowerCase() === "cod" ? "cod" : "online",
                                        advanceAmount: 0,
                                        notes: "",
                                      });
                                      const createdOrders = batchResponse?.data?.orders ?? batchResponse?.data?.data?.orders ?? [];
                                      completed = Array.isArray(createdOrders) && createdOrders.length ? createdOrders.length : selected.length;
                                      toast.success(`Atomically created ${completed} B2B order${completed === 1 ? "" : "s"}.`);
                                      setSelectedQuantities({});
                                      setBatchIdempotencyKey("");
                                      await queryClient.invalidateQueries({ queryKey: ["b2b", "rfqs"] });
                                      await queryClient.invalidateQueries({ queryKey: ["b2b", "rfq", "offers", r.id] });
                                    } catch (err: any) {
                                      toast.error(err?.message || "The batch was not confirmed. Retry with the same selection; the same idempotency key will be reused.");
                                      await queryClient.invalidateQueries({ queryKey: ["b2b", "rfqs"] });
                                      await queryClient.invalidateQueries({ queryKey: ["b2b", "rfq", "offers", r.id] });
                                    } finally {
                                      setAcceptingSelected(false);
                                    }
                                  }}>{acceptingSelected ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <CheckCircle className="mr-2 h-4 w-4" />}Accept selected ({selectedKg} kg)</Button>
                                </div>
                              </div>
                              {selected.length > 0 ? <div className="space-y-1">{selected.map((offer: any) => <div key={offer.id} className="flex flex-wrap justify-between gap-2 text-sm text-slate-700"><span>{offer.farmerInfo?.farmName || "Farmer"} · {selectedQuantities[offer.id]} kg × ₹{offer.pricePerKg}/kg</span><strong>₹{(Number(selectedQuantities[offer.id]) * Number(offer.pricePerKg || 0)).toLocaleString("en-IN")}</strong></div>)}</div> : <p className="text-sm text-slate-500">No quotes selected yet. Use the Select checkbox on a farmer quote below.</p>}
                            </div>
                          );
                        })()}
                        {(() => {
                          const best = bestOffer(r, offersData?.data?.offers || []);
                          return best ? (
                            <div className="flex items-center gap-2 rounded-lg border border-violet-200 bg-violet-50 p-3 text-sm text-violet-800">
                              <Bot className="h-4 w-4 shrink-0" />
                              <span>
                                <strong>Best overall value:</strong> {best.farmerInfo?.farmName} at ₹{best.pricePerKg}/kg
                                {best.farmerInfo?.rating ? ` · ★ ${Number(best.farmerInfo.rating).toFixed(1)}` : ""}
                                {best.farmerInfo?.isVerified ? " · verified" : ""} — good price, quality and supply.
                              </span>
                            </div>
                          ) : null;
                        })()}
                        <div className="overflow-x-auto rounded-xl border border-slate-200">
                          <div className="border-b bg-slate-50 px-3 py-2">
                            <p className="text-sm font-semibold text-slate-800">Side-by-side quote comparison</p>
                            <p className="text-xs text-slate-500">Compare price, supply, grade, delivery timing and farmer trust before selecting an offer.</p>
                          </div>
                          <table className="min-w-[760px] w-full text-left text-sm">
                            <thead className="bg-white text-xs uppercase text-slate-500"><tr><th className="px-3 py-2">Product</th><th className="px-3 py-2">Farmer</th><th className="px-3 py-2">Price/kg</th><th className="px-3 py-2">Available</th><th className="px-3 py-2">Quality</th><th className="px-3 py-2">Delivery</th><th className="px-3 py-2">Reliability</th><th className="px-3 py-2">Budget</th></tr></thead>
                            <tbody>
                              {rankOffers(r, offersData?.data?.offers || []).filter((offer: any) => {
                                if (String(offer.status).toLowerCase() !== "pending") return false;
                                const line = productLineForOffer(r, offer);
                                const requestedGrade = String(line?.qualityGrade || r.qualityGrade || "").trim();
                                if (offerFilter === "budget") return offer._withinBudget;
                                if (offerFilter === "quantity") return offer._canCoverRemaining;
                                if (offerFilter === "delivery") {
                                  if (!offer.expectedDeliveryDate || !r.requiredDate) return false;
                                  const d = new Date(offer.expectedDeliveryDate).getTime();
                                  const due = new Date(r.requiredDate).getTime();
                                  return Number.isFinite(d) && Number.isFinite(due) && d <= due;
                                }
                                if (offerFilter === "quality") return Boolean(requestedGrade) && String(offer.qualityGrade || "").trim().toLowerCase() === requestedGrade.toLowerCase();
                                return true;
                              }).map((offer: any) => (
                                <tr key={"compare-" + offer.id} className="border-t">
                                  <td className="px-3 py-2 font-semibold text-emerald-800">{offer._productName || offer.productName || r.productName}</td>
                                  <td className="px-3 py-2 font-medium">{offer.farmerInfo?.farmName || "Farmer"}{offer.farmerInfo?.isVerified ? " ✓" : ""}</td>
                                  <td className="px-3 py-2">₹{Number(offer.pricePerKg || 0).toLocaleString("en-IN")}</td>
                                  <td className="px-3 py-2">{Number(offer.availableQuantityKg ?? offer.minOrderKg ?? 0).toLocaleString("en-IN")} kg</td>
                                  <td className="px-3 py-2">{offer.qualityGrade || "Not specified"}{productLineForOffer(r, offer)?.qualityGrade && String(offer.qualityGrade || "").toLowerCase() === String(productLineForOffer(r, offer).qualityGrade).toLowerCase() ? " ✓" : ""}</td>
                                  <td className="px-3 py-2">{offer.expectedDeliveryDate || "Not specified"}</td>
                                  <td className="px-3 py-2">{offer.farmerInfo?.rating ? "★ " + Number(offer.farmerInfo.rating).toFixed(1) + "/5" : "No rating"} · {offer.farmerInfo?.isVerified ? "Verified" : "Unverified"}</td>
                                  <td className="px-3 py-2">{offer._withinBudget ? "Within budget" : "Over budget"}</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                        {productLinesOf(r).map((productLine: any, productIndex: number) => {
                        const productOffers = rankOffers(r, offersData?.data?.offers || [])
                          .filter((offer: any) => Number(offer._productIndex ?? 0) === productIndex)
                          .filter((offer: any) => {
                            const requestedGrade = String(productLineForOffer(r, offer)?.qualityGrade || productLine.qualityGrade || r.qualityGrade || "").trim();
                            if (offerFilter === "budget") return offer._withinBudget;
                            if (offerFilter === "quantity") return offer._canCoverRemaining;
                            if (offerFilter === "delivery") {
                              if (!offer.expectedDeliveryDate || !r.requiredDate) return false;
                              const delivery = new Date(offer.expectedDeliveryDate).getTime();
                              const deadline = new Date(r.requiredDate).getTime();
                              return Number.isFinite(delivery) && Number.isFinite(deadline) && delivery <= deadline;
                            }
                            if (offerFilter === "quality") return Boolean(requestedGrade) && String(offer.qualityGrade || "").trim().toLowerCase() === requestedGrade.toLowerCase();
                            return true;
                          });
                        return (
                          <section key={productIndex} className="space-y-3 rounded-xl border border-slate-200 p-3">
                            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3">
                              <div>
                                <h4 className="font-semibold text-slate-900">Farmer quotes for {productLine.productName}</h4>
                                <p className="text-xs text-slate-500">
                                  {r.recurring
                                    ? `${productLine.totalQuantityKg ?? productLine.quantityPerDeliveryKg ?? productLine.quantityKg ?? "—"} kg per delivery`
                                    : `${productLine.totalQuantityKg ?? productLine.quantityKg ?? "—"} kg requested`}
                                  {" · "}
                                  {Number(productLine.remainingQuantityKg ?? productLine.totalQuantityKg ?? productLine.quantityKg ?? productLine.quantityPerDeliveryKg ?? 0).toLocaleString("en-IN")} kg remaining
                                </p>
                              </div>
                              <Badge variant={productOffers.length > 0 ? "success" : "secondary"}>
                                {productOffers.length} quote{productOffers.length === 1 ? "" : "s"}
                              </Badge>
                            </div>
                            {productOffers.length === 0 ? (
                              <p className="rounded-lg bg-slate-50 px-3 py-4 text-center text-sm text-slate-500">
                                No {productLine.productName} quotes yet. Farmers can submit a separate quote for this product under the same RFQ.
                              </p>
                            ) : (
                              <div className="space-y-3">
                                {productOffers.map((o: any) => {
                          const isBest = bestOffer(r, offersData?.data?.offers || [])?.id === o.id;
                          const offerQty = Math.max(0, Number(o.availableQuantityKg ?? o.minOrderKg ?? 0));
                          const rfqRemaining = Math.max(0, Number(o._requestedRemainingQuantity ?? 0));
                          const selectedQty = Number(selectedQuantities[o.id] || 0);
                          const otherSelectedQty = Object.entries(selectedQuantities).reduce((sum, [id, qty]) => {
                            if (id === o.id) return sum;
                            const otherOffer = (offersData?.data?.offers || []).find((candidate: any) => candidate.id === id);
                            if (!otherOffer || Number(otherOffer.rfqProductIndex ?? otherOffer._productIndex ?? 0) !== Number(o.rfqProductIndex ?? o._productIndex ?? 0)) return sum;
                            return sum + Math.max(0, Number(qty) || 0);
                          }, 0);
                          const maxForThisOffer = Math.max(0, Math.min(offerQty, rfqRemaining - otherSelectedQty));
                          return (
                            <div key={o.id} className={`flex flex-wrap items-center justify-between gap-3 rounded-lg border p-3 ${isBest && o.status === "pending" ? "border-violet-300 bg-violet-50/40" : ""}`}>
                              <div className="min-w-0">
                                <div className="flex items-center gap-2">
                                  <div className="flex flex-wrap items-center gap-2">
                                    <p className="font-medium">{o.farmerInfo?.farmName || "Farmer"}</p>
                                    <Badge variant="outline">{o._productName || o.productName || r.productName}</Badge>
                                  </div>
                                  {o.farmerInfo?.isVerified ? <ShieldCheck className="h-4 w-4 text-emerald-600" /> : null}
                                  {isBest && o.status === "pending" ? <Badge variant="outline" className="text-violet-700">🤖 Best</Badge> : null}
                                </div>
                                <div className="mt-1 grid gap-2 text-sm sm:grid-cols-3">
                                  <p className="text-slate-700"><span className="text-xs text-slate-500">Price</span><br /><strong>₹{o.pricePerKg}/kg</strong></p>
                                  <p className="text-slate-700"><span className="text-xs text-slate-500">Can supply</span><br /><strong>{o.availableQuantityKg || o.minOrderKg || 0} kg</strong></p>
                                  <p className="text-slate-700"><span className="text-xs text-slate-500">Quality grade</span><br /><strong>{o.qualityGrade || "Not specified"}</strong></p>
                                  <p className="text-slate-700"><span className="text-xs text-slate-500">Est. value of available quantity</span><br /><strong>₹{(Number(o.pricePerKg || 0) * Number(o.availableQuantityKg || o.minOrderKg || 0)).toLocaleString("en-IN")}</strong></p>
                                </div>
                                <div className="mt-2 flex flex-wrap gap-1.5">
                                  <Badge variant={o._withinBudget ? "success" : "destructive"}>{o._withinBudget ? "Within budget" : "Above budget"}</Badge>
                                  <Badge variant={o._canCoverRemaining ? "success" : "outline"}>{o._canCoverRemaining ? "Covers remaining quantity" : "Partial supply"}</Badge>
                                  {r.qualityGrade ? <Badge variant={o._qualityMatches && o.qualityGrade ? "success" : "outline"}>{o.qualityGrade ? `Grade ${o.qualityGrade}${o._qualityMatches ? " · matches" : " · differs"}` : "Quality grade not supplied"}</Badge> : (o.qualityGrade ? <Badge variant="outline">Grade {o.qualityGrade}</Badge> : null)}
                                  {o.farmerInfo?.isVerified ? <Badge variant="outline">Verified farmer</Badge> : <Badge variant="outline">Verification unavailable</Badge>}
                                </div>
                                <p className="flex flex-wrap gap-3 text-xs text-gray-400">
                                  {o.farmerInfo?.rating ? (
                                    <span className="flex items-center gap-1 text-yellow-600"><Star className="h-3.5 w-3.5 fill-yellow-400 text-yellow-400" /> {Number(o.farmerInfo.rating).toFixed(1)}</span>
                                  ) : null}
                                  {o.farmerInfo?.city ? <span className="flex items-center gap-1"><MapPin className="h-3 w-3" /> {o.farmerInfo.city}</span> : null}
                                  {o.expectedDeliveryDate ? <span className="flex items-center gap-1"><CalendarDays className="h-3 w-3" /> {o.expectedDeliveryDate}</span> : null}
                                  <span className="flex items-center gap-1"><Truck className="h-3 w-3" /> {(o.deliveryMethod || "farmer_delivery").replace(/_/g, " ")}</span>
                                </p>
                                {!o._withinBudget ? (
                                  <p className="mt-1 flex items-center gap-1 text-xs text-amber-700"><AlertTriangle className="h-3 w-3" /> This quote exceeds the RFQ budget. Review before accepting.</p>
                                ) : null}
                                {o.message ? <p className="mt-1 text-xs text-gray-500">{o.message}</p> : null}
                              </div>
                              <div className="flex flex-col items-end gap-2">
                                <Badge variant={o.status === "accepted" ? "success" : "secondary"}>
                                   {isReplacementSourcingRfq(r) && String(o.status).toLowerCase() === "declined"
                                     ? "Previously submitted · available for replacement review"
                                     : o.status}
                                 </Badge>
                                {o.status === "pending" && !isReplacementSourcingRfq(r) && (
                                  <div className="flex flex-wrap items-center justify-end gap-2">
                                    <label className="flex cursor-pointer items-center gap-1.5 text-sm font-medium text-emerald-800">
                                      <input
                                        type="checkbox"
                                        checked={selectedQty > 0}
                                        disabled={maxForThisOffer <= 0 && selectedQty <= 0}
                                        onChange={(event) => setSelectedQuantities((current) => {
                                          if (!event.target.checked) {
                                            const next = { ...current };
                                            delete next[o.id];
                                            return next;
                                          }
                                          const nextQty = Math.min(offerQty, Math.max(0, rfqRemaining - otherSelectedQty));
                                          return nextQty > 0 ? { ...current, [o.id]: nextQty } : current;
                                        })}
                                      />
                                      Select
                                    </label>
                                    {selectedQty > 0 ? (
                                      <div className="flex items-center gap-2">
                                        <label className="text-xs text-slate-500" htmlFor={`qty-${o.id}`}>Accept kg</label>
                                        <Input id={`qty-${o.id}`} className="w-24" type="number" min="0.01" step="0.01" max={maxForThisOffer} value={selectedQty} onChange={(event) => {
                                          const value = Number(event.target.value);
                                          setSelectedQuantities((current) => {
                                            const other = Object.entries(current).reduce((sum, [id, qty]) => {
                                              if (id === o.id) return sum;
                                              const otherOffer = (offersData?.data?.offers || []).find((candidate: any) => candidate.id === id);
                                              if (!otherOffer || Number(otherOffer.rfqProductIndex ?? otherOffer._productIndex ?? 0) !== Number(o.rfqProductIndex ?? o._productIndex ?? 0)) return sum;
                                              return sum + Math.max(0, Number(qty) || 0);
                                            }, 0);
                                            const allowed = Math.max(0, Math.min(offerQty, rfqRemaining - other));
                                            if (!event.target.value || value <= 0) return { ...current, [o.id]: 0 };
                                            return { ...current, [o.id]: Math.min(value, allowed) };
                                          });
                                        }} />
                                        <span className="text-xs text-slate-500">max {maxForThisOffer} kg</span>
                                      </div>
                                    ) : null}
                                    <Button size="sm" variant="outline" onClick={() => setAcceptingOffer(o)}>
                                      <CheckCircle className="mr-1.5 h-4 w-4" /> Accept individually
                                    </Button>
                                  </div>
                                )}
                              </div>
                            </div>
                          );
                                })}
                              </div>
                            )}
                          </section>
                        );
                      })}
                      </>
                    )}
                  </CardContent>
                </Card>
              )}
            </div>
          ))}
        </div>
      )}

      {acceptingOffer && (
        <AcceptDialog
          offer={acceptingOffer}
          rfq={rfqs.find((r: any) => r.id === expandedRfq)}
          onClose={() => setAcceptingOffer(null)}
        />
      )}
    </div>
  );
}
