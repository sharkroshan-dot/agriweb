"use client";

import { useEffect, useRef, useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import {
  FileText,
  Loader2,
  Send,
  MapPin,
  CalendarDays,
  Clock,
  ShieldCheck,
  PackageSearch,
  CheckCircle,
  ShoppingBag,
  RefreshCw,
  Bot,
  AlertCircle,
  Upload,
} from "lucide-react";
import { api } from "../../../../lib/api/client";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../../../components/ui/card";
import { Button } from "../../../../components/ui/button";
import { Input } from "../../../../components/ui/input";
import { Badge } from "../../../../components/ui/badge";
import toast from "react-hot-toast";

const SCOPES = ["all", "nearby", "district", "state", "national"];

function scopeOf(rfq: any): string {
  // Visibility is selected by the business on the RFQ and is shared by every
  // farmer. A farmer's personal distance is display-only; it must never move
  // the same RFQ between Nearby/State/District tabs for different farmers.
  const visibility = String(rfq.visibility || "state").trim().toLowerCase();
  return SCOPES.includes(visibility) && visibility !== "all" ? visibility : "state";
}

function PillTabs({
  options,
  value,
  onChange,
}: {
  options: { key: string; label: string; icon?: any; count?: number }[];
  value: string;
  onChange: (key: string) => void;
}) {
  return (
    <div className="flex gap-1 rounded-xl bg-slate-100 p-1">
      {options.map((o) => {
        const selected = value === o.key;
        return (
          <button
            key={o.key}
            onClick={() => onChange(o.key)}
            className={`flex flex-1 items-center justify-center gap-2 rounded-lg px-4 py-2 text-sm font-medium transition ${
              selected ? "bg-emerald-600 text-white shadow-sm" : "text-slate-600 hover:bg-white/70 hover:text-emerald-700"
            }`}
          >
            {o.icon}
            {o.label}
            {o.count != null && (
              <span
                className={`rounded-full px-2 py-0.5 text-xs font-semibold ${
                  selected ? "bg-amber-100 text-amber-700" : "bg-emerald-100 text-emerald-700"
                }`}
              >
                {o.count}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );
}

function QuoteForm({ rfq, onDone }: { rfq: any; onDone: () => void }) {
  const queryClient = useQueryClient();
  const [price, setPrice] = useState(String(rfq.priceCeilingPerKg || rfq.budgetMaxPerKg || ""));
  // Default to the buyer requested quantity, not the farmer stock quantity.
  const requestedQty = Number(rfq.remainingQuantityKg ?? rfq.quantityKg ?? rfq.quantityPerDeliveryKg ?? rfq.quantityPerWeekKg ?? 0) || 0;
  const farmerStockQty = Number(rfq.availableKg ?? 0) || 0;
  const canQuoteProduct = rfq.canSupply === true && farmerStockQty > 0;
  const maxQuoteQty = canQuoteProduct
    ? Math.min(farmerStockQty, requestedQty > 0 ? requestedQty : farmerStockQty)
    : 0;
  const [qty, setQty] = useState(String(maxQuoteQty > 0 ? maxQuoteQty : ""));
  const [eta, setEta] = useState("");
  const [qualityGrade, setQualityGrade] = useState(String(rfq.qualityGrade || "Standard"));
  const [message, setMessage] = useState("");
  const [aiRec, setAiRec] = useState<any>(null);

  const aiMutation = useMutation({
    mutationFn: (payload: { productName: string; city?: string }) =>
      api.post("/b2b/ai/price-recommendation", payload),
    onSuccess: (res: any) => setAiRec(res?.data),
    onError: (err: any) => toast.error(err?.message || "AI price check failed"),
  });

  const submit = useMutation({
    mutationFn: (payload: any) => api.post(`/b2b/rfqs/${rfq.id}/offers`, payload),
    onSuccess: () => {
      toast.success("Quote submitted! The business buyer has been notified.");
      onDone();
      queryClient.invalidateQueries({ queryKey: ["b2b", "farmer", "rfqs"] });
      queryClient.invalidateQueries({ queryKey: ["farmer", "purchase-requests"] });
    },
    onError: (err: any) => toast.error(err?.message || "Failed to submit quote"),
  });

  const priceNum = Number(price) || 0;
  const qtyNum = Number(qty) || 0;
  const total = priceNum * qtyNum;

  return (
    <Card className="border-emerald-200">
      <CardHeader>
        <CardTitle className="text-sm">Submit your quote for {rfq.productName}</CardTitle>
        <CardDescription>
          {rfq.quantityKg != null ? `${rfq.quantityKg} kg` : `${rfq.quantityPerWeekKg ?? "—"} kg/week`}
          {rfq.qualityGrade ? ` · ${rfq.qualityGrade}` : ""}
          {rfq.budgetMinPerKg != null && rfq.budgetMaxPerKg != null ? ` · budget ₹${rfq.budgetMinPerKg}–₹${rfq.budgetMaxPerKg}/kg` : ""}
          {rfq.priceCeilingPerKg != null ? ` · ceiling ₹${rfq.priceCeilingPerKg}/kg` : ""}
        </CardDescription>
      </CardHeader>
      <CardContent className="grid gap-3 sm:grid-cols-2">
        <div className="space-y-1">
          <label className="text-xs font-medium text-gray-500">Your price (₹/kg) *</label>
          <Input type="number" min="1" value={price} onChange={(e) => setPrice(e.target.value)} />
        </div>
        <div className="space-y-1">
          <label className="text-xs font-medium text-gray-500">Quantity you can supply (kg) *</label>
          <Input
            type="number"
            min="0.1"
            step="0.1"
            max={maxQuoteQty > 0 ? maxQuoteQty : undefined}
            value={qty}
            disabled={!canQuoteProduct}
            onChange={(e) => setQty(e.target.value)}
          />
          <p className="text-[11px] text-slate-500">
            Buyer needs: <strong>{requestedQty > 0 ? `${requestedQty} kg` : "quantity not specified"}</strong>
            {rfq.availableKg != null ? ` · Your stock: ${rfq.availableKg} kg` : ""}
          </p>
          {!canQuoteProduct ? <p className="text-[11px] font-medium text-amber-700">You cannot submit this quote until this product has available stock in your farm inventory.</p> : null}
          {requestedQty > 0 && qtyNum > requestedQty ? (
            <p className="text-[11px] text-amber-700">Your quote quantity cannot exceed the buyer's requested quantity.</p>
          ) : null}
          {farmerStockQty > 0 && qtyNum > farmerStockQty ? (
            <p className="text-[11px] text-amber-700">Your quote quantity cannot exceed your available stock.</p>
          ) : null}
        </div>
        <div className="space-y-1">
          <label className="text-xs font-medium text-gray-500">Quality grade you can supply *</label>
          <select value={qualityGrade} onChange={(e) => setQualityGrade(e.target.value)} className="h-10 w-full rounded-md border border-gray-200 bg-white px-3 text-sm">
            <option value="Premium">Premium</option><option value="Organic">Organic</option><option value="Grade A">Grade A</option><option value="Grade B">Grade B</option><option value="Grade C">Grade C</option><option value="Standard">Standard</option>
          </select>
          {rfq.qualityGrade ? <p className="text-[11px] text-slate-500">Buyer requested: {rfq.qualityGrade}</p> : null}
        </div>
        <div className="space-y-1">
          <label className="text-xs font-medium text-gray-500">Expected delivery</label>
          <Input type="date" value={eta} onChange={(e) => setEta(e.target.value)} />
        </div>
        <div className="space-y-1 sm:col-span-2">
          <label className="text-xs font-medium text-gray-500">Message to buyer</label>
          <Input value={message} onChange={(e) => setMessage(e.target.value)} placeholder="Quality, packaging, farm details…" />
        </div>
        <div className="rounded-lg bg-emerald-50 p-3 text-sm text-emerald-800 sm:col-span-2">
          Total: ₹{total.toLocaleString("en-IN")} ({qtyNum} kg × ₹{priceNum}/kg)
        </div>
        <div className="sm:col-span-2">
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={aiMutation.isPending}
            onClick={() => aiMutation.mutate({ productName: rfq.productName || "", city: rfq.deliveryCity || undefined })}
          >
            {aiMutation.isPending ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <Bot className="mr-1.5 h-4 w-4" />}
            AI price check
          </Button>
          {aiRec && aiRec.count === 0 && (
            <p className="mt-2 rounded-lg border border-violet-200 bg-violet-50 p-2.5 text-sm text-violet-800">
              🤖 {aiRec.notes || "Not enough price data yet."}
            </p>
          )}
          {aiRec && aiRec.count > 0 && (
            <div className="mt-2 space-y-1.5 rounded-lg border border-violet-200 bg-violet-50 p-3 text-sm text-violet-800">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="font-medium">🤖 Market range: ₹{aiRec.minPerKg}–₹{aiRec.maxPerKg}/kg · median ₹{aiRec.medianPerKg}/kg</p>
                <span className="rounded-full bg-violet-200/70 px-2 py-0.5 text-xs font-medium">
                  Confidence {aiRec.confidenceScore}%
                </span>
              </div>
              <p className="text-xs">Recommended price: ₹{aiRec.suggestedPricePerKg}/kg</p>
              <p className="text-xs">{aiRec.notes}</p>
              <Button type="button" size="sm" onClick={() => setPrice(String(aiRec.suggestedPricePerKg))}>
                Use ₹{aiRec.suggestedPricePerKg}/kg
              </Button>
            </div>
          )}
        </div>
        <div className="sm:col-span-2">
          <Button
            className="w-full"
            disabled={!canQuoteProduct || !price || !qty || Number(price) <= 0 || Number(qty) <= 0 || Number(qty) > maxQuoteQty || submit.isPending}
            onClick={() =>
              submit.mutate({
                productName: rfq.productName,
                pricePerKg: Number(price),
                availableQuantityKg: Number(qty),
                deliveryMethod: "dedicated_transport",
                expectedDeliveryDate: eta || null,
                qualityGrade,
                message,
              })
            }
          >
            {submit.isPending ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Send className="mr-2 h-4 w-4" />}
            Submit Quote
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

function FarmerGoodsReceiptDisputeCard({ order }: { order: any }) {
  const queryClient = useQueryClient();
  const receipt = order.goodsReceipt || {};
  const canRespond = String(receipt.status || "").toLowerCase() === "dispute_open";
  const [proposal, setProposal] = useState("replacement");
  const [notes, setNotes] = useState("");
  const [evidenceUrls, setEvidenceUrls] = useState("");
  const [uploadingEvidence, setUploadingEvidence] = useState(false);
  const uploadEvidenceFiles = async (files: File[]) => {
    const currentUrls = evidenceUrls.split(/\r?\n/).map((value) => value.trim()).filter(Boolean);
    if (currentUrls.length + files.length > 5) {
      toast.error("You can attach up to five supporting photos.");
      return;
    }
    setUploadingEvidence(true);
    try {
      const apiBaseUrl = (process.env.NEXT_PUBLIC_API_URL || process.env.API_URL || "http://localhost:8000/api/v1")
        .replace(/\/api\/v1\/?$/, "")
        .replace(/\/$/, "");
      const uploadedUrls: string[] = [];
      for (const file of files) {
        const response: any = await api.upload("/products/upload", file);
        const relativeUrl = response?.data?.url;
        if (!relativeUrl) throw new Error("The photo upload did not return a file URL.");
        uploadedUrls.push(/^https?:\/\//i.test(relativeUrl) ? relativeUrl : apiBaseUrl + (relativeUrl.startsWith("/") ? relativeUrl : "/" + relativeUrl));
      }
      setEvidenceUrls((current) => [...current.split(/\r?\n/).map((value) => value.trim()).filter(Boolean), ...uploadedUrls].slice(0, 5).join("\n"));
      toast.success(uploadedUrls.length === 1 ? "Supporting photo uploaded." : uploadedUrls.length + " supporting photos uploaded.");
    } catch (error: any) {
      toast.error(error?.message || "Could not upload supporting evidence.");
    } finally {
      setUploadingEvidence(false);
    }
  };

  const responseMutation = useMutation({
    mutationFn: (payload: any) => api.post(`/b2b/orders/${encodeURIComponent(order.id || order._id)}/goods-receipt/respond`, payload),
    onSuccess: async (response: any) => {
      toast.success(response?.data?.message || "Response sent to the business");
      setNotes("");
      setEvidenceUrls("");
      await queryClient.invalidateQueries({ queryKey: ["b2b", "farmer", "orders"] });
    },
    onError: (error: any) => toast.error(error?.message || "Could not send your dispute response"),
  });

  return (
    <Card className="border-amber-200">
      <CardContent className="space-y-3 p-4">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <p className="font-semibold text-slate-900">{order.orderNumber} · {order.productName || "B2B produce"}</p>
            <p className="text-xs text-slate-500">Business {order.businessInfo?.businessName || order.businessName || "Buyer"} · {order.quantityKg || 0} kg ordered</p>
          </div>
          <Badge variant="warning">Business reported an issue</Badge>
        </div>
        <div className="grid grid-cols-3 gap-2 rounded-lg bg-slate-50 p-3 text-center">
          <div><p className="text-xs text-slate-500">Received</p><p className="font-bold">{receipt.receivedQuantityKg ?? "—"} kg</p></div>
          <div><p className="text-xs text-slate-500">Accepted</p><p className="font-bold">{receipt.acceptedQuantityKg ?? "—"} kg</p></div>
          <div><p className="text-xs text-slate-500">Issues</p><p className="text-xs font-semibold">{(receipt.issueTypes || []).map((value: string) => value.replace(/_/g, " ")).join(", ") || "Review notes"}</p></div>
        </div>
        <div className="rounded-lg border border-amber-100 bg-amber-50/60 p-3">
          <p className="text-xs font-semibold uppercase tracking-wide text-amber-800">Buyer inspection notes</p>
          <p className="mt-1 whitespace-pre-wrap text-sm text-slate-700">{receipt.notes || "No additional inspection notes were provided."}</p>
          {(receipt.evidenceUrls || []).map((url: string) => (
            <a key={url} href={url} target="_blank" rel="noreferrer" className="mt-1 block text-xs font-semibold text-emerald-700 underline">Open buyer evidence</a>
          ))}
        </div>
        {receipt.farmerResponse ? (
          <div className="rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-sm">
            <p className="font-semibold text-emerald-900">Your response: {String(receipt.farmerResponse.proposal || "").replace(/_/g, " ")}</p>
            <p className="mt-1 whitespace-pre-wrap text-slate-700">{receipt.farmerResponse.notes}</p>
          </div>
        ) : null}
        <div className="space-y-1">
          <label className="text-sm font-semibold text-slate-800">Your proposed resolution</label>
          <select disabled={!canRespond} value={proposal} onChange={(event) => setProposal(event.target.value)} className="h-10 w-full rounded-lg border border-slate-200 bg-white px-3 text-sm disabled:bg-slate-100 disabled:text-slate-500">
            <option value="replacement">Send replacement produce</option>
            <option value="credit_or_refund">Offer a credit / refund for business agreement</option>
            <option value="explanation">Provide an explanation or clarification</option>
            <option value="contest">Disagree with the inspection and provide evidence</option>
          </select>
        </div>
        <div className="space-y-1">
          <label className="text-sm font-semibold text-slate-800">Response details</label>
          <textarea disabled={!canRespond} value={notes} onChange={(event) => setNotes(event.target.value)} rows={3} maxLength={3000} placeholder={canRespond ? "Explain what happened and how you propose to resolve the issue…" : "Your response has been sent. Waiting for the business to review it."} className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:border-emerald-500 focus:ring-2 focus:ring-emerald-100 disabled:bg-slate-100" />
        </div>
        <div className="space-y-1">
          <label className="text-sm font-semibold text-slate-800">Supporting evidence links (optional)</label>
          <textarea disabled={!canRespond || uploadingEvidence} value={evidenceUrls} onChange={(event) => setEvidenceUrls(event.target.value)} rows={2} placeholder="One HTTP or HTTPS link per line" className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:border-emerald-500 focus:ring-2 focus:ring-emerald-100 disabled:bg-slate-100" />
          <div className="flex flex-wrap items-center gap-3">
            <label className={"inline-flex cursor-pointer items-center gap-2 rounded-lg border border-slate-200 px-3 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50 " + (!canRespond || uploadingEvidence ? "pointer-events-none opacity-60" : "")}>
              <input type="file" accept="image/*" multiple disabled={!canRespond || uploadingEvidence} className="sr-only" onChange={async (event) => {
                const files = Array.from(event.target.files || []);
                event.target.value = "";
                if (files.length) await uploadEvidenceFiles(files);
              }} />
              {uploadingEvidence ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Upload className="h-3.5 w-3.5" />}
              {uploadingEvidence ? "Uploading photos…" : "Upload supporting photos"}
            </label>
            <p className="text-xs text-slate-500">Up to five photos. Link-based evidence is also supported.</p>
          </div>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <p className="max-w-md text-xs text-slate-500">Your response is sent to the buyer. It does not automatically change the order payment or invoice.</p>
          <Button size="sm" disabled={!canRespond || !notes.trim() || responseMutation.isPending || uploadingEvidence} onClick={() => responseMutation.mutate({
            proposal,
            notes,
            evidenceUrls: evidenceUrls.split(/\r?\n/).map((value) => value.trim()).filter(Boolean),
          })}>
            {responseMutation.isPending ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}
            {responseMutation.isPending ? "Sending…" : canRespond ? "Send response" : "Response sent · awaiting buyer"}
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}


export default function FarmerB2bRfqsPage() {
  const [openFor, setOpenFor] = useState<string | null>(null);
  const [scope, setScope] = useState("all");
  const [search, setSearch] = useState("");
  const [view, setView] = useState<"one-off" | "recurring">("one-off");
  const hasAutoSelectedView = useRef(false);

  const { data: rfqData, isLoading, isError, error, refetch } = useQuery({
    queryKey: ["b2b", "farmer", "rfqs"],
    queryFn: async () => {
      const response: any = await api.get("/b2b/rfqs", { params: { status: "open", limit: 200 } });

      // The shared API client may return either the raw API envelope
      // ({ success, data: { rfqs } }) or its flattened form
      // ({ success, rfqs, data: { rfqs } }). Normalize both without
      // accidentally turning a valid response into an empty list.
      const candidates = [
        response?.rfqs,
        response?.data?.rfqs,
        response?.data?.data?.rfqs,
        response?.data?.data?.data?.rfqs,
        response?.data?.items,
        response?.data?.data?.items,
        response?.items,
      ];
      const rfqs = candidates.find((value) => Array.isArray(value));
      if (Array.isArray(rfqs)) return { rfqs };

      // An empty list is valid only when the API explicitly returned a
      // recognizable list/count payload; unexpected response shapes should
      // be surfaced as an error instead of misleading farmers with "0 RFQs".
      const knownEmpty = [
        response?.count,
        response?.data?.count,
        response?.data?.data?.count,
      ].some((count) => count === 0);
      if (knownEmpty) return { rfqs: [] };

      throw new Error("The RFQ API returned an unexpected response. Please retry or check the backend response.");
    },
    retry: 2,
    staleTime: 0,
    refetchOnMount: "always",
    refetchOnWindowFocus: true,
    refetchInterval: 15000,
  });

  const allRfqs = Array.isArray(rfqData?.rfqs) ? rfqData.rfqs : [];

  const { data: farmerOrdersData } = useQuery({
    queryKey: ["b2b", "farmer", "orders"],
    queryFn: async () => {
      const response: any = await api.get("/b2b/orders");
      const candidates = [
        response?.data?.orders,
        response?.orders,
        response?.data?.data?.orders,
      ];
      const orders = candidates.find((value) => Array.isArray(value));
      return { orders: Array.isArray(orders) ? orders : [] };
    },
    refetchInterval: 15000,
    refetchOnWindowFocus: true,
  });
  const farmerOrders = farmerOrdersData?.orders || [];
  const openGoodsReceiptDisputes = farmerOrders.filter((order: any) =>
    String(order.status || "").toLowerCase() === "delivered"
    && ["dispute_open", "response_received"].includes(String(order.goodsReceipt?.status || "").toLowerCase())
  );

  const scopeCounts: Record<string, number> = {
    all: allRfqs.length,
    nearby: allRfqs.filter((r: any) => scopeOf(r) === "nearby").length,
    district: allRfqs.filter((r: any) => scopeOf(r) === "district").length,
    state: allRfqs.filter((r: any) => scopeOf(r) === "state").length,
    national: allRfqs.filter((r: any) => scopeOf(r) === "national").length,
  };

  const rfqs = allRfqs
    .filter((r: any) => (scope === "all" ? true : scopeOf(r) === scope))
    .filter((r: any) => {
      if (!search.trim()) return true;
      const needle = search.trim().toLowerCase();
      return String(r.productName || "").toLowerCase().includes(needle)
        || (Array.isArray(r.products) && r.products.some((line: any) => String(line.productName || "").toLowerCase().includes(needle)));
    });

  const oneOff = rfqs.filter((r: any) => !r.recurring);
  const recurring = rfqs.filter((r: any) => r.recurring);

  // On the first successful load, select the tab that actually has RFQs.
  // This prevents existing recurring RFQs from appearing to have vanished
  // simply because the empty One-off tab is selected by default.
  useEffect(() => {
    if (hasAutoSelectedView.current || isLoading || isError) return;
    if (oneOff.length === 0 && recurring.length > 0) setView("recurring");
    hasAutoSelectedView.current = true;
  }, [isLoading, isError, oneOff.length, recurring.length]);

  if (isLoading) {
    return (
      <div className="flex h-40 items-center justify-center">
        <Loader2 className="h-8 w-8 animate-spin text-emerald-600" />
      </div>
    );
  }

  if (isError) {
    return (
      <div className="mx-auto max-w-3xl rounded-xl border border-amber-200 bg-amber-50 p-5 text-amber-900">
        <div className="flex items-start gap-3">
          <AlertCircle className="mt-0.5 h-5 w-5 shrink-0" />
          <div className="flex-1">
            <h2 className="font-semibold">Business RFQs could not be loaded</h2>
            <p className="mt-1 text-sm">{(error as any)?.message || "The RFQ request failed. Check that the backend is running and your farmer session is valid."}</p>
            <Button className="mt-3" variant="outline" onClick={() => refetch()}>Retry loading RFQs</Button>
          </div>
        </div>
      </div>
    );
  }

  const renderRfq = (r: any) => {
    const products = Array.isArray(r.products) && r.products.length
      ? r.products
      : [{
          productName: r.productName,
          category: r.category,
          quantityKg: r.quantityKg,
          quantityPerDeliveryKg: r.quantityPerWeekKg,
          qualityGrade: r.qualityGrade,
          priceCeilingPerKg: r.priceCeilingPerKg,
          budgetMinPerKg: r.budgetMinPerKg,
          budgetMaxPerKg: r.budgetMaxPerKg,
          canSupply: r.canSupply,
          availableKg: r.availableKg,
          productIndex: 0,
        }];
    return (
    <div key={r.id} className="space-y-2">
      <Card>
        <CardContent className="space-y-3 p-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-center gap-2">
              <p className="font-medium">
                {(r.businessInfo?.businessType || "Business").replace(/_/g, " ").replace(/\b\w/g, (c: string) => c.toUpperCase())} ·{" "}
                {r.businessInfo?.businessName || "Business"}
              </p>
              {r.businessInfo?.isVerified ? (
                <span className="flex items-center gap-1 text-xs text-emerald-600"><ShieldCheck className="h-3.5 w-3.5" /> Verified</span>
              ) : null}
              <Badge variant="outline">{scopeOf(r)}</Badge>
            </div>
            <div className="flex flex-wrap items-center gap-2 text-xs text-gray-400">
              {r.distanceKm != null ? <span>📍 {r.distanceKm} km away</span> : null}
              <span>{r.offerCount ?? 0} offers</span>
              {r.closingIn ? <span className="text-amber-700">⏰ closes in {r.closingIn}</span> : null}
            </div>
          </div>

          <div className="rounded-lg border p-3">
            <div className="flex flex-wrap items-center gap-2">
              <p className="text-lg font-semibold">{products.length === 1 ? products[0].productName : `${products.length} products in one RFQ`}</p>
              {r.recurring ? <Badge variant="outline">Recurring supply</Badge> : <Badge variant="outline">One-off order</Badge>}
              <Badge variant="outline">Payment: {r.paymentTerms ? String(r.paymentTerms).replace(/_/g, " ") : "Not selected"}</Badge>
              {r.replacementSourcingOpen ? <Badge variant="success">Replacement quote requested</Badge> : null}
            </div>
            <p className="mt-1 text-xs text-slate-500">One business request · {products.length} product line{products.length === 1 ? "" : "s"}. Submit a separate quote for each product you can supply.</p>
            <div className="mt-3 divide-y rounded-lg border border-slate-200">
              {products.map((line: any, index: number) => {
                const productIndex = Number(line.productIndex ?? index);
                const offer = (r.myProductOffers || []).find((item: any) =>
                  Number(item.productIndex) === productIndex
                  || String(item.productName || "").trim().toLowerCase() === String(line.productName || "").trim().toLowerCase()
                ) || (index === 0 && r.myOfferStatus ? { status: r.myOfferStatus } : null);
                const required = Number(line.totalQuantityKg ?? line.quantityKg ?? line.quantityPerDeliveryKg ?? 0);
                const remaining = Number(line.remainingQuantityKg ?? required);
                const availableStock = Number(line.availableKg ?? 0);
                const canQuoteProduct = line.canSupply === true && Number.isFinite(availableStock) && availableStock > 0;
                const isOpen = openFor === `${r.id}:${productIndex}`;
                const quoteRfq = {
                  ...r,
                  ...line,
                  productName: line.productName || r.productName,
                  quantityKg: r.recurring ? null : (line.quantityKg ?? line.totalQuantityKg ?? required),
                  quantityPerWeekKg: r.recurring ? (line.quantityPerDeliveryKg ?? line.totalQuantityKg ?? required) : null,
                  qualityGrade: line.qualityGrade || r.qualityGrade,
                  priceCeilingPerKg: line.priceCeilingPerKg ?? r.priceCeilingPerKg,
                  budgetMinPerKg: line.budgetMinPerKg ?? r.budgetMinPerKg,
                  budgetMaxPerKg: line.budgetMaxPerKg ?? r.budgetMaxPerKg,
                  remainingQuantityKg: remaining,
                  canSupply: canQuoteProduct,
                  availableKg: availableStock,
                };
                return (
                  <div key={productIndex} className="flex flex-wrap items-center justify-between gap-3 p-3">
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <p className="font-semibold text-slate-900">{line.productName}</p>
                        {line.category ? <Badge variant="outline">{line.category}</Badge> : null}
                        {line.qualityGrade || r.qualityGrade ? <Badge variant="outline">{line.qualityGrade || r.qualityGrade}</Badge> : null}
                      </div>
                      <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1 text-sm text-slate-600">
                        <span>{r.recurring ? `${required || "—"} kg per delivery` : `${required || "—"} kg requested`}</span>
                        {remaining < required ? <span>{remaining} kg remaining</span> : null}
                        {line.availableKg != null ? <span>Your available stock: {line.availableKg} kg</span> : null}
                        {line.budgetMinPerKg != null && line.budgetMaxPerKg != null
                          ? <span>Budget ₹{line.budgetMinPerKg}–₹{line.budgetMaxPerKg}/kg</span>
                          : (line.priceCeilingPerKg != null ? <span>Max ₹{line.priceCeilingPerKg}/kg</span> : null)}
                      </div>
                      {canQuoteProduct
                        ? <p className="mt-1 flex items-center gap-1 text-xs font-medium text-emerald-700"><CheckCircle className="h-3.5 w-3.5" /> Available to quote · {availableStock} kg in your stock</p>
                        : <p className="mt-1 flex items-center gap-1 text-xs font-medium text-amber-700"><AlertCircle className="h-3.5 w-3.5" /> {line.canSupply ? "No available stock for this product. Restock it before submitting a quote." : "This product is not listed in your farm inventory. Add it and record available stock before quoting."}</p>}
                    </div>
                    <div className="flex shrink-0 items-center gap-2">
                      {offer ? (
                        <Badge variant="success" className="gap-1"><CheckCircle className="h-3.5 w-3.5" /> Offered · {offer.status}</Badge>
                      ) : (
                        <Button
                          size="sm"
                          variant={isOpen ? "outline" : "default"}
                          disabled={isOpen ? false : (remaining <= 0 || !canQuoteProduct || r.replacementSourcingOpen)}
                          onClick={() => setOpenFor(isOpen ? null : `${r.id}:${productIndex}`)}
                        >
                          {isOpen ? "Close quote" : canQuoteProduct ? `Quote ${line.productName}` : "No stock"}
                        </Button>
                      )}
                    </div>
                    {isOpen && canQuoteProduct ? (
                      <div className="w-full">
                        <QuoteForm rfq={quoteRfq} onDone={() => setOpenFor(null)} />
                      </div>
                    ) : null}
                  </div>
                );
              })}
            </div>
            {r.recurring ? (
              <div className="mt-3 rounded-lg border border-emerald-100 bg-emerald-50/60 p-3">
                <div className="mb-2 flex items-center gap-2 text-sm font-semibold text-emerald-900">
                  <RefreshCw className="h-4 w-4" /> Recurring delivery plan
                </div>
                <div className="grid gap-3 text-sm sm:grid-cols-2 lg:grid-cols-3">
                  <div>
                    <p className="text-xs text-slate-500">Delivery frequency</p>
                    <p className="font-medium text-slate-800">
                      {String(r.recurrenceFrequency || r.frequency || "Weekly").replace(/^./, (c: string) => c.toUpperCase())}
                      {Number(r.recurrenceInterval || 1) > 1 ? ` · every ${r.recurrenceInterval} periods` : ""}
                    </p>
                  </div>
                  <div>
                    <p className="text-xs text-slate-500">Contract start</p>
                    <p className="font-medium text-slate-800">{r.scheduleStartDate ? new Date(r.scheduleStartDate).toLocaleDateString("en-IN") : "Not specified"}</p>
                  </div>
                  <div>
                    <p className="text-xs text-slate-500">Contract end</p>
                    <p className="font-medium text-slate-800">{r.scheduleEndDate ? new Date(r.scheduleEndDate).toLocaleDateString("en-IN") : "Not specified"}</p>
                  </div>
                  <div>
                    <p className="text-xs text-slate-500">Quality requirement</p>
                    <p className="font-medium text-slate-800">{r.qualityGrade || "Standard"}</p>
                  </div>
                  <div>
                    <p className="text-xs text-slate-500">Delivery time</p>
                    <p className="font-medium text-slate-800">{r.deliveryTimeSlot || "To be agreed"}</p>
                  </div>
                </div>
                {r.cancellationTerms ? (
                  <div className="mt-3 border-t border-emerald-100 pt-2">
                    <p className="text-xs text-slate-500">Quality / cancellation terms</p>
                    <p className="text-sm text-slate-700">{r.cancellationTerms}</p>
                  </div>
                ) : null}
                {r.replacementSourcingOpen ? (
                  <p className="mt-3 rounded-md border border-amber-200 bg-amber-50 p-3 text-xs leading-5 text-amber-900">
                    This recurring RFQ has already been awarded. The business is requesting a replacement quote for a specific delivery; submitting or updating your quote does not create a normal second contract. The business will compare your quote and current stock before selecting a replacement supplier.
                  </p>
                ) : (
                  <p className="mt-3 text-xs leading-5 text-emerald-800">
                    This is a repeating supply request, not a single order. If the business accepts your quote, the contract still needs your acceptance before scheduled deliveries can be generated.
                  </p>
                )}
              </div>
            ) : null}
            <div className="mt-2 flex flex-wrap gap-4 text-sm text-gray-500">
              {r.requiredDate ? (
                <span className="flex items-center gap-1.5"><CalendarDays className="h-4 w-4" /> {r.requiredDate}{r.deliveryTimeSlot ? `, ${r.deliveryTimeSlot}` : ""}</span>
              ) : r.deliveryDays ? (
                <span className="flex items-center gap-1.5"><CalendarDays className="h-4 w-4" /> {r.deliveryDays}</span>
              ) : null}
              {r.deliveryCity || r.deliveryDistrict || r.deliveryState ? (
                <span className="flex items-center gap-1.5"><MapPin className="h-4 w-4" /> {[r.deliveryAddress, r.deliveryCity, r.deliveryDistrict, r.deliveryState].filter(Boolean).join(", ")}</span>
              ) : null}
            </div>
          </div>

          {r.notes ? <p className="text-xs text-gray-500">{r.notes}</p> : null}

          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap gap-3 text-xs text-gray-400">
              {r.businessInfo?.city ? <span className="flex items-center gap-1"><MapPin className="h-3 w-3" /> {r.businessInfo.city}</span> : null}
              {r.rfqNumber ? <span className="flex items-center gap-1"><Clock className="h-3 w-3" /> {r.rfqNumber}</span> : null}
            </div>
            <span className="text-xs text-slate-500">{products.length} product line{products.length === 1 ? "" : "s"} · quote products individually</span>
          </div>
        </CardContent>
      </Card>
    </div>
    );
  };

  const section = (title: string, description: string, icon: any, list: any[]) => (
    <div className="space-y-3">
      <div className="flex items-center gap-3">
        <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-emerald-100 text-emerald-700">
          {icon}
        </div>
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <h2 className="text-lg font-semibold text-gray-800">{title}</h2>
            <span className="rounded-full bg-emerald-50 px-2 py-0.5 text-xs font-medium text-emerald-700">{list.length}</span>
          </div>
          <p className="text-xs text-gray-500">{description}</p>
        </div>
      </div>
      {list.length === 0 ? (
        <Card>
          <CardContent className="flex flex-col items-center py-8 text-center text-sm text-gray-400">
            <PackageSearch className="mb-2 h-8 w-8 text-gray-300" />
            No open {title.toLowerCase()} right now. Check back soon.
          </CardContent>
        </Card>
      ) : (
        <div className="space-y-3">{list.map(renderRfq)}</div>
      )}
    </div>
  );

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <FileText className="h-6 w-6 text-emerald-600" />
            <h1 className="text-2xl font-bold">Business RFQs</h1>
          </div>
          <p className="mt-1 text-sm text-gray-500">
            Verified businesses are looking for reliable suppliers. Bid on requests that fit your farm.
          </p>
        </div>
        <Input className="max-w-xs" value={search} onChange={(e) => setSearch(e.target.value)} placeholder="🔎 Search RFQs…" />
      </div>

      {openGoodsReceiptDisputes.length > 0 ? (
        <section className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 className="text-lg font-semibold text-amber-950">Business goods-receipt disputes</h2>
              <p className="text-sm text-slate-500">Respond to quantity or quality concerns reported by buyers for your delivered B2B orders.</p>
            </div>
            <Badge variant="warning">{openGoodsReceiptDisputes.length} awaiting resolution</Badge>
          </div>
          <div className="space-y-3">
            {openGoodsReceiptDisputes.map((order: any) => (
              <FarmerGoodsReceiptDisputeCard key={order.id || order._id} order={order} />
            ))}
          </div>
        </section>
      ) : null}

      <PillTabs
        value={scope}
        onChange={setScope}
        options={SCOPES.map((s) => ({
          key: s,
          label: s === "all" ? "All" : s === "nearby" ? "Nearby" : s[0].toUpperCase() + s.slice(1),
          icon: s === "nearby" ? <MapPin className="h-4 w-4" /> : undefined,
          count: scopeCounts[s],
        }))}
      />

      {/* One-off / Recurring toggle */}
      <PillTabs
        value={view}
        onChange={(k) => setView(k as "one-off" | "recurring")}
        options={[
          { key: "one-off", label: "One-off Orders", icon: <ShoppingBag className="h-4 w-4" />, count: oneOff.length },
          { key: "recurring", label: "Recurring Supply", icon: <RefreshCw className="h-4 w-4" />, count: recurring.length },
        ]}
      />

      {view === "one-off" ? (
        section("One-off Orders", "Single delivery requests. Bid once and fulfill a one-time order.", <ShoppingBag className="h-5 w-5" />, oneOff)
      ) : (
        section("Recurring Supply", "Ongoing weekly supply contracts with a regular delivery schedule.", <RefreshCw className="h-5 w-5" />, recurring)
      )}
    </div>
  );
}