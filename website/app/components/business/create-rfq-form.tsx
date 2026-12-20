"use client";

import { useEffect, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Bot, Loader2, Plus, MapPin, LocateFixed } from "lucide-react";
import { api } from "../../lib/api/client";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../ui/card";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import { Badge } from "../ui/badge";
import toast from "react-hot-toast";

const QUALITY_GRADES = ["Grade A", "Grade B", "Grade C", "Premium", "Organic", "Standard"];
const PRODUCT_CATEGORIES = ["Vegetables", "Fruits", "Grains", "Pulses", "Spices", "Dairy", "Oilseeds", "Flowers", "Other"];
const VISIBILITY = ["nearby", "district", "state", "national"];

const createProductLine = (id: string) => ({
  id,
  productName: "",
  category: "",
  quantityKg: 1,
  quantityPerDeliveryKg: 1,
  qualityGrade: "Grade A",
  budgetMinPerKg: "",
  budgetMaxPerKg: "",
  priceCeilingPerKg: "",
});

const emptyForm = {
  productName: "",
  category: "",
  recurring: false,
  recurrenceFrequency: "weekly",
  recurrenceInterval: 1,
  scheduleStartDate: "",
  scheduleEndDate: "",
  paymentTerms: "",
  cancellationTerms: "",
  qualityGrade: "Grade A",
  requiredDate: "",
  deliveryTimeSlot: "6–9 AM",
  deliveryCity: "",
  deliveryState: "",
  deliveryDistrict: "",
  deliveryAddress: "",
  deliveryLocation: null as { type: string; coordinates: [number, number]; latitude: number; longitude: number } | null,
  priceCeilingPerKg: "",
  budgetMinPerKg: "",
  budgetMaxPerKg: "",
  deadline: "",
  visibility: "state",
  notes: "",
};

export function CreateRfqForm({ onDone, initialRecurring = false }: { onDone?: () => void; initialRecurring?: boolean }) {
  const queryClient = useQueryClient();
  const [form, setForm] = useState(() => ({ ...emptyForm, recurring: initialRecurring }));
  const [productLines, setProductLines] = useState([createProductLine("product-1")]);
  const [aiRecByProduct, setAiRecByProduct] = useState<Record<string, any>>({});
  const [productSuggestions, setProductSuggestions] = useState<any[]>([]);
  const [activeProductIndex, setActiveProductIndex] = useState<number | null>(null);
  const [addressSuggestions, setAddressSuggestions] = useState<any[]>([]);
  const [addressFocused, setAddressFocused] = useState(false);

  const createMutation = useMutation({
    mutationFn: (payload: any) => api.post("/b2b/rfqs", payload),
    onSuccess: () => {
      toast.success("RFQ published! Farmers near you are now notified.");
      if (onDone) onDone();
      queryClient.invalidateQueries({ queryKey: ["b2b", "rfqs"] });
    },
    onError: (err: any) => toast.error(err?.message || "Failed to publish RFQ"),
  });

  const aiMutation = useMutation({
    mutationFn: async (payload: { productLineId: string; productName: string; city?: string; qualityGrade?: string }) => {
      const { productLineId, ...request } = payload;
      const response: any = await api.post("/b2b/ai/price-recommendation", request);
      return { productLineId, recommendation: response?.data };
    },
    onSuccess: (result) => setAiRecByProduct((current) => ({
      ...current,
      [result.productLineId]: result.recommendation,
    })),
    onError: (err: any) => toast.error(err?.message || "AI price check failed"),
  });

  const [locationLoading, setLocationLoading] = useState(false);

  // Load the selected category's product catalogue and filter locally. This
  // deliberately does not send a one-character query to the API because some
  // search indexes ignore very short terms; one-letter and partial matches
  // therefore behave consistently.
  useEffect(() => {
    const activeLine = activeProductIndex === null ? null : productLines[activeProductIndex];
    if (!activeLine?.category || !activeLine.productName.trim()) {
      setProductSuggestions([]);
      return;
    }
    let cancelled = false;
    const timer = window.setTimeout(async () => {
      try {
        const response: any = await api.get("/products/search", {
          params: { limit: 100, sortBy: "createdAt", sortOrder: "desc" },
        });
        const rows = response?.products || response?.data?.products || response?.data?.data?.products ||
          (Array.isArray(response?.data) ? response.data : Array.isArray(response) ? response : []);
        const needle = activeLine.productName.trim().toLocaleLowerCase();
        const selectedCategory = activeLine.category.trim().toLocaleLowerCase();
        const normalize = (value: any) => String(
          typeof value === "object" && value !== null
            ? value.name || value.title || value.label || value.categoryName || ""
            : value || ""
        ).trim().toLocaleLowerCase().replace(/s$/, "");
        const matches = rows.filter((item: any) => {
          const name = String(item.name || item.productName || item.title || "").trim().toLocaleLowerCase();
          const category = normalize(item.category || item.categoryName || item.categoryDetails);
          return name.includes(needle) && category === normalize(selectedCategory);
        }).slice(0, 10);
        if (!cancelled) setProductSuggestions(matches);
      } catch {
        if (!cancelled) setProductSuggestions([]);
      }
    }, 120);
    return () => { cancelled = true; window.clearTimeout(timer); };
  }, [activeProductIndex, productLines]);

  // Address autocomplete is only a suggestion list. Coordinates and address
  // fields are committed after the buyer selects a suggestion or clicks Find.
  useEffect(() => {
    const query = form.deliveryAddress.trim();
    if (!addressFocused || query.length < 2) {
      setAddressSuggestions([]);
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      try {
        const response = await fetch(
          `https://nominatim.openstreetmap.org/search?format=jsonv2&limit=6&addressdetails=1&countrycodes=in&q=${encodeURIComponent(query)}`,
          { headers: { Accept: "application/json" }, signal: controller.signal },
        );
        if (!response.ok) return;
        const rows = await response.json();
        setAddressSuggestions(Array.isArray(rows) ? rows : []);
      } catch {
        if (!controller.signal.aborted) setAddressSuggestions([]);
      }
    }, 350);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [form.deliveryAddress, addressFocused]);

  const applyAddressResult = (match: any) => {
    const address = match.address || {};
    const addressParts = String(match.display_name || "").split(",").map((part: string) => part.trim()).filter(Boolean);
    // In rural Indian addresses Nominatim commonly returns hamlet/village and
    // county without a separate city field. Use the first meaningful locality
    // token as locality, and keep district/state distinct.
    const city = address.suburb || address.neighbourhood || address.quarter || address.village ||
      address.hamlet || address.town || address.city || address.municipality ||
      address.city_district || addressParts[0] || "";
    const district = address.state_district || address.district || address.county ||
      addressParts.find((part: string) => /district/i.test(part))?.replace(/district/i, "").trim() || "";
    const state = address.state || address.region || "";
    const latitude = Number(match.lat);
    const longitude = Number(match.lon);
    setForm((current) => ({
      ...current,
      deliveryAddress: match.display_name || current.deliveryAddress,
      deliveryCity: city || current.deliveryCity,
      deliveryDistrict: district || current.deliveryDistrict || city,
      deliveryState: state || current.deliveryState,
      deliveryLocation: Number.isFinite(latitude) && Number.isFinite(longitude) ? {
        type: "Point", coordinates: [longitude, latitude], latitude, longitude,
      } : current.deliveryLocation,
    }));
    setAddressSuggestions([]);
    setAddressFocused(false);
  };

  const set = (k: string, v: any) => setForm((f) => ({ ...f, [k]: v }));

  const geocodeManualAddress = async () => {
    const query = form.deliveryAddress.trim();
    if (!query) {
      toast.error("Enter a delivery address first.");
      return;
    }

    setLocationLoading(true);
    try {
      const response = await fetch(
        `https://nominatim.openstreetmap.org/search?format=jsonv2&limit=1&addressdetails=1&countrycodes=in&q=${encodeURIComponent(query)}`,
        { headers: { Accept: "application/json" } },
      );
      if (!response.ok) throw new Error("Address lookup failed");
      const results = await response.json();
      const match = results?.[0];
      if (!match) {
        toast.error("Could not find that address on the map. Check the address or use live location.");
        return;
      }

      const latitude = Number(match.lat);
      const longitude = Number(match.lon);
      const address = match.address || {};
      setForm((current) => ({
        ...current,
        deliveryAddress: current.deliveryAddress.trim() || match.display_name || query,
        deliveryCity: current.deliveryCity || address.suburb || address.neighbourhood || address.quarter ||
          address.village || address.hamlet || address.town || address.city || address.municipality ||
          address.city_district || String(match.display_name || "").split(",")[0]?.trim() || "",
        deliveryState: current.deliveryState || address.state || address.region || "",
        deliveryDistrict: current.deliveryDistrict || address.state_district || address.district ||
          address.county || "",
        deliveryLocation: {
          type: "Point",
          coordinates: [longitude, latitude],
          latitude,
          longitude,
        },
      }));
      toast.success("Address location found and saved for delivery routing.");
    } catch {
      toast.error("Could not look up the address. You can still enter it manually or use live location.");
    } finally {
      setLocationLoading(false);
    }
  };

  const useLiveLocation = () => {
    if (!("geolocation" in navigator)) {
      toast.error("Live location is not supported by this browser. Enter the address manually.");
      return;
    }

    setLocationLoading(true);
    navigator.geolocation.getCurrentPosition(
      async ({ coords }) => {
        const latitude = coords.latitude;
        const longitude = coords.longitude;
        const location = {
          type: "Point",
          coordinates: [longitude, latitude] as [number, number],
          latitude,
          longitude,
        };

        try {
          const response = await fetch(
            `https://nominatim.openstreetmap.org/reverse?format=jsonv2&lat=${latitude}&lon=${longitude}&zoom=18&addressdetails=1`,
            { headers: { Accept: "application/json" } },
          );
          if (!response.ok) throw new Error("Address lookup failed");

          const result = await response.json();
          const address = result.address || {};
          const city = address.city || address.town || address.village || address.municipality || address.county || "";
          const state = address.state || address.region || "";
          const district = address.state_district || address.county || address.city_district || "";
          const formattedAddress = result.display_name || `${latitude.toFixed(6)}, ${longitude.toFixed(6)}`;

          setForm((current) => ({
            ...current,
            deliveryAddress: formattedAddress,
            deliveryCity: current.deliveryCity || city,
            deliveryState: current.deliveryState || state,
            deliveryDistrict: current.deliveryDistrict || district,
            deliveryLocation: location,
          }));
          toast.success("Live location added. Please verify the address before publishing.");
        } catch {
          setForm((current) => ({
            ...current,
            deliveryAddress: `${latitude.toFixed(6)}, ${longitude.toFixed(6)}`,
            deliveryLocation: location,
          }));
          toast.error("Coordinates saved, but the street address could not be found. Enter the address manually.");
        } finally {
          setLocationLoading(false);
        }
      },
      (error) => {
        setLocationLoading(false);
        toast.error(
          error.code === error.PERMISSION_DENIED
            ? "Location permission denied. Allow location access or enter the address manually."
            : error.code === error.TIMEOUT
              ? "Getting your location timed out. Please try again."
              : "Could not get your live location. Enter the address manually.",
        );
      },
      { enableHighAccuracy: true, timeout: 15000, maximumAge: 60000 },
    );
  };

  return (
    <Card className="border-emerald-200">
      <CardHeader>
        <CardTitle className="text-base">Publish a Request for Quote</CardTitle>
        <CardDescription>
          Tell farmers what your business needs and they will bid with their best price.
        </CardDescription>
      </CardHeader>
      <CardContent className="grid gap-4 sm:grid-cols-2">
        <div className="space-y-3 sm:col-span-2 rounded-xl border border-emerald-100 bg-emerald-50/30 p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="font-semibold text-slate-900">Products in this RFQ</h3>
              <p className="text-xs text-slate-500">Each product has its own quantity, quality grade, minimum budget, maximum budget and AI price check. Delivery and payment details remain shared by this RFQ.</p>
            </div>
            <Button type="button" variant="outline" size="sm" onClick={() => setProductLines((rows) => [...rows, createProductLine(`product-${Date.now()}`)])}>
              <Plus className="mr-1 h-4 w-4" /> Add Product
            </Button>
          </div>
          {productLines.map((line, index) => {
            const aiRec = aiRecByProduct[line.id];
            return (
              <div key={line.id} className="space-y-3 rounded-lg border border-slate-200 bg-white p-3 sm:p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <p className="text-sm font-semibold text-slate-900">Product {index + 1} · {line.productName || "New product"}</p>
                  <Button type="button" size="sm" variant="outline" disabled={productLines.length === 1} onClick={() => {
                    setProductLines((rows) => rows.filter((row) => row.id !== line.id));
                    setAiRecByProduct((current) => {
                      const next = { ...current };
                      delete next[line.id];
                      return next;
                    });
                    if (activeProductIndex === index) setActiveProductIndex(null);
                  }}>Remove product</Button>
                </div>
                <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                  <div className="space-y-1">
                    <label className="text-xs font-medium text-slate-600">Product name *</label>
                    <div className="relative">
                      <Input value={line.productName} onFocus={() => setActiveProductIndex(index)} onChange={(e) => {
                        setActiveProductIndex(index);
                        setProductLines((rows) => rows.map((row) => row.id === line.id ? { ...row, productName: e.target.value } : row));
                        setAiRecByProduct((current) => ({ ...current, [line.id]: null }));
                      }} placeholder="Type product name…" autoComplete="off" />
                      {activeProductIndex === index && productSuggestions.length > 0 && (
                        <div className="absolute z-30 mt-1 max-h-56 w-full overflow-auto rounded-lg border border-slate-200 bg-white p-1 shadow-xl">
                          {productSuggestions.map((item: any) => (
                            <button key={item._id || item.id || item.name} type="button" className="flex w-full items-center justify-between rounded-md px-3 py-2 text-left text-sm hover:bg-emerald-50" onMouseDown={(event) => event.preventDefault()} onClick={() => {
                              setProductLines((rows) => rows.map((row) => row.id === line.id ? { ...row, productName: item.name || item.productName } : row));
                              setAiRecByProduct((current) => ({ ...current, [line.id]: null }));
                              setProductSuggestions([]);
                              setActiveProductIndex(null);
                            }}>
                              <span className="font-medium text-slate-800">{item.name || item.productName}</span><span className="text-xs text-slate-500">{item.category}</span>
                            </button>
                          ))}
                        </div>
                      )}
                    </div>
                  </div>
                  <div className="space-y-1">
                    <label className="text-xs font-medium text-slate-600">Category *</label>
                    <select value={line.category} onChange={(e) => {
                      setActiveProductIndex(index);
                      setProductSuggestions([]);
                      setProductLines((rows) => rows.map((row) => row.id === line.id ? { ...row, category: e.target.value } : row));
                    }} className="h-11 w-full rounded-xl border border-slate-200 bg-white px-4 pr-10 text-sm text-slate-900 shadow-sm outline-none transition hover:border-slate-300 focus:border-emerald-500 focus:ring-4 focus:ring-emerald-500/10">
                      <option value="">Select category</option>
                      {PRODUCT_CATEGORIES.map((category) => <option key={category} value={category}>{category}</option>)}
                    </select>
                  </div>
                  <div className="space-y-1">
                    <label className="text-xs font-medium text-slate-600">{form.recurring ? "Quantity per delivery (kg) *" : "Quantity (kg) *"}</label>
                    <Input type="number" min="0.1" step="0.1" value={form.recurring ? line.quantityPerDeliveryKg : line.quantityKg} onChange={(e) => setProductLines((rows) => rows.map((row) => row.id === line.id ? { ...row, [form.recurring ? "quantityPerDeliveryKg" : "quantityKg"]: Number(e.target.value) } : row))} />
                  </div>
                </div>

                <div className="grid gap-3 border-t border-slate-100 pt-3 sm:grid-cols-2 lg:grid-cols-4">
                  <div className="space-y-1">
                    <label className="text-xs font-medium text-slate-600">Quality grade for {line.productName || "this product"} *</label>
                    <select value={line.qualityGrade} onChange={(e) => {
                      setProductLines((rows) => rows.map((row) => row.id === line.id ? { ...row, qualityGrade: e.target.value } : row));
                      setAiRecByProduct((current) => ({ ...current, [line.id]: null }));
                    }} className="h-11 w-full rounded-xl border border-slate-200 bg-white px-3 text-sm text-slate-900 shadow-sm outline-none focus:border-emerald-500 focus:ring-4 focus:ring-emerald-500/10">
                      {QUALITY_GRADES.map((grade) => <option key={grade} value={grade}>{grade}</option>)}
                    </select>
                  </div>
                  <div className="space-y-1">
                    <label className="text-xs font-medium text-slate-600">Budget minimum (₹/kg) *</label>
                    <Input type="number" min="0" step="0.01" required value={line.budgetMinPerKg} onChange={(e) => setProductLines((rows) => rows.map((row) => row.id === line.id ? { ...row, budgetMinPerKg: e.target.value } : row))} placeholder="Minimum rate" />
                  </div>
                  <div className="space-y-1">
                    <label className="text-xs font-medium text-slate-600">Budget maximum (₹/kg) *</label>
                    <Input type="number" min="0.01" step="0.01" required value={line.budgetMaxPerKg} onChange={(e) => setProductLines((rows) => rows.map((row) => row.id === line.id ? { ...row, budgetMaxPerKg: e.target.value } : row))} placeholder="Maximum rate" />
                  </div>
                  <div className="space-y-1">
                    <label className="text-xs font-medium text-slate-600">Price ceiling (₹/kg, optional)</label>
                    <Input type="number" min="0.01" step="0.01" value={line.priceCeilingPerKg} onChange={(e) => setProductLines((rows) => rows.map((row) => row.id === line.id ? { ...row, priceCeilingPerKg: e.target.value } : row))} placeholder="Optional upper cap" />
                  </div>
                </div>
                <div className="space-y-2 rounded-lg border border-violet-100 bg-violet-50/50 p-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <p className="text-sm font-semibold text-violet-950">AI price check · {line.productName || "Select a product"}</p>
                      <p className="text-xs text-violet-700">Recommendations are calculated separately for this product and quality grade.</p>
                    </div>
                    <Button type="button" variant="outline" size="sm" disabled={!line.productName.trim() || aiMutation.isPending} onClick={() => {
                      setAiRecByProduct((current) => ({ ...current, [line.id]: null }));
                      aiMutation.mutate({
                        productLineId: line.id,
                        productName: line.productName.trim(),
                        city: form.deliveryCity.trim() || form.deliveryDistrict.trim() || undefined,
                        qualityGrade: line.qualityGrade || undefined,
                      });
                    }}>
                      {aiMutation.isPending ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <Bot className="mr-1.5 h-4 w-4" />}
                      AI price check
                    </Button>
                  </div>
                  {aiRec && (
                    <div className="space-y-2.5 rounded-lg border border-violet-200 bg-white p-3 text-sm text-violet-800">
                      {aiRec.count === 0 ? (
                        <p>🤖 {aiRec.notes || "Not enough price data yet. Enter your own budget range for this product."}</p>
                      ) : (
                        <>
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="font-semibold">🤖 {line.productName} price intelligence</span>
                              <Badge variant="outline" className="border-violet-300 bg-white/60 text-xs capitalize text-violet-700">
                                {aiRec.source === "blended" ? "Market blend" : aiRec.source}{aiRec.cityMatched ? " · selected city" : ""}
                              </Badge>
                            </div>
                            <span className="rounded-full bg-violet-100 px-2 py-0.5 text-xs font-medium text-violet-800">Confidence {aiRec.confidenceScore}%</span>
                          </div>
                          <div className="rounded-lg bg-violet-50/60 p-2.5">
                            <p className="flex items-center justify-between"><span className="text-xs">Current market range</span><span className="font-medium">₹{aiRec.minPerKg}–₹{aiRec.maxPerKg}/kg</span></p>
                            <p className="mt-1 flex items-center justify-between"><span className="text-xs">Recommended RFQ budget</span><span className="font-semibold">₹{aiRec.recommendedMin}–₹{aiRec.recommendedMax}/kg</span></p>
                            <p className="mt-1 flex items-center justify-between"><span className="text-xs">Suggested price</span><span className="text-base font-bold text-emerald-700">₹{aiRec.suggestedPricePerKg}/kg</span></p>
                          </div>
                          {aiRec.reasons?.length > 0 && <ul className="list-inside list-disc space-y-0.5 text-xs">{aiRec.reasons.map((reason: string) => <li key={reason}>{reason}</li>)}</ul>}
                          <p className="text-xs text-violet-700">{aiRec.notes}</p>
                          <div className="flex flex-wrap gap-2">
                            <Button type="button" size="sm" onClick={() => setProductLines((rows) => rows.map((row) => row.id === line.id ? {
                              ...row,
                              budgetMinPerKg: String(aiRec.recommendedMin),
                              budgetMaxPerKg: String(aiRec.recommendedMax),
                              priceCeilingPerKg: String(aiRec.recommendedMax),
                            } : row))}>
                              Use {line.productName} budget ₹{aiRec.recommendedMin}–₹{aiRec.recommendedMax}/kg
                            </Button>
                            <Button type="button" size="sm" variant="outline" onClick={() => setProductLines((rows) => rows.map((row) => row.id === line.id ? {
                              ...row,
                              priceCeilingPerKg: String(aiRec.suggestedPricePerKg),
                            } : row))}>
                              Use suggested ₹{aiRec.suggestedPricePerKg}/kg
                            </Button>
                          </div>
                        </>
                      )}
                    </div>
                  )}
                </div>
              </div>
            );
          })}
        </div>

        <div className="space-y-1 sm:col-span-2">
          {form.recurring && <div className="rounded-lg border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-900 sm:col-span-2"><strong>Recurring Supply Contract</strong><p className="mt-1">Set the delivery schedule and terms below. After a farmer quote is accepted, the agreement must be confirmed by the farmer before scheduled B2B orders can be generated.</p></div>}
          <div className="flex gap-1 rounded-xl bg-slate-100 p-1">
            {[{ key: false, label: "One-off order" }, { key: true, label: "Recurring supply" }].map((o) => (
              <button
                key={String(o.key)}
                type="button"
                aria-pressed={form.recurring === o.key}
                onClick={() => setForm((current) => ({
                  ...current,
                  recurring: o.key,
                }))}
                className={`flex flex-1 items-center justify-center rounded-lg px-4 py-2.5 text-sm font-medium transition-colors ${
                  form.recurring === o.key
                    ? "bg-emerald-600 text-white shadow-sm"
                    : "bg-white text-slate-600 hover:bg-emerald-50 hover:text-emerald-700"
                }`}
              >
                {o.label}
              </button>
            ))}
          </div>
        </div>

        {form.recurring && (
          <>
            <div className="space-y-1">
              <label className="text-xs font-medium text-gray-500">Delivery frequency *</label>
              <select value={form.recurrenceFrequency} onChange={(e) => set("recurrenceFrequency", e.target.value)} className="h-11 w-full rounded-xl border border-slate-200 bg-white px-4 pr-10 text-sm text-slate-900 shadow-sm outline-none transition hover:border-slate-300 focus:border-emerald-500 focus:ring-4 focus:ring-emerald-500/10">
                <option value="daily">Daily</option>
                <option value="weekly">Weekly</option>
                <option value="monthly">Monthly</option>
              </select>
            </div>
            <div className="space-y-1">
              <label className="text-xs font-medium text-gray-500">Repeat every *</label>
              <Input type="number" min="1" max="12" value={form.recurrenceInterval} onChange={(e) => set("recurrenceInterval", Number(e.target.value))} />
            </div>
            <div className="space-y-1">
              <label className="text-xs font-medium text-gray-500">Schedule start date *</label>
              <Input type="date" value={form.scheduleStartDate} onChange={(e) => set("scheduleStartDate", e.target.value)} />
            </div>
            <div className="space-y-1">
              <label className="text-xs font-medium text-gray-500">Schedule end date *</label>
              <Input type="date" min={form.scheduleStartDate || undefined} value={form.scheduleEndDate} onChange={(e) => set("scheduleEndDate", e.target.value)} />
            </div>
            <div className="space-y-1 sm:col-span-2">
              <label className="text-xs font-medium text-gray-500">Cancellation / quality terms</label>
              <Input value={form.cancellationTerms} onChange={(e) => set("cancellationTerms", e.target.value)} placeholder="Quality checks, notice period, cancellation rules" />
            </div>
          </>
        )}
        <div className="space-y-1">
          <label className="text-xs font-medium text-gray-500">Quality grade</label>
          <select
            value={form.qualityGrade}
            onChange={(e) => set("qualityGrade", e.target.value)}
            className="h-11 w-full rounded-xl border border-slate-200 bg-white px-4 pr-10 text-sm text-slate-900 shadow-sm outline-none transition hover:border-slate-300 focus:border-emerald-500 focus:ring-4 focus:ring-emerald-500/10"
          >
            {QUALITY_GRADES.map((q) => <option key={q} value={q}>{q}</option>)}
          </select>
        </div>
        <div className="space-y-1">
          <label className="text-xs font-medium text-gray-500">Payment terms *</label>
          <select
            value={form.paymentTerms}
            onChange={(e) => set("paymentTerms", e.target.value)}
            required
            className="h-11 w-full rounded-xl border border-slate-200 bg-white px-4 pr-10 text-sm text-slate-900 shadow-sm outline-none transition hover:border-slate-300 focus:border-emerald-500 focus:ring-4 focus:ring-emerald-500/10"
          >
            <option value="" disabled>Select a payment method</option>
            <option value="advance">Advance payment</option>
            <option value="cod">Cash on delivery</option>
            <option value="net_7">Payment within 7 days</option>
            <option value="net_15">Payment within 15 days</option>
            <option value="net_30">Payment within 30 days</option>
          </select>
          <p className="text-xs text-slate-500">
            These agreed payment terms are published with the RFQ so farmers can review them before quoting. The actual payment channel (Razorpay, UPI, card or COD collection) is selected when the quote is accepted or the order is paid.
          </p>
        </div>

        {!form.recurring && (
          <>
            <div className="space-y-1">
              <label className="text-xs font-medium text-gray-500">Required date</label>
              <Input type="date" value={form.requiredDate} onChange={(e) => set("requiredDate", e.target.value)} />
            </div>
            <div className="space-y-1">
              <label className="text-xs font-medium text-gray-500">Delivery time slot</label>
              <Input value={form.deliveryTimeSlot} onChange={(e) => set("deliveryTimeSlot", e.target.value)} placeholder="e.g. 6–9 AM" />
            </div>
          </>
        )}

        {/* City, state and district are derived from the delivery address lookup or live location. */}
        <div className="space-y-1">
          <label className="text-xs font-medium text-gray-500">Budget min (₹/kg)</label>
          <Input type="number" min="0" value={form.budgetMinPerKg} onChange={(e) => set("budgetMinPerKg", e.target.value)} />
        </div>
        <div className="space-y-1">
          <label className="text-xs font-medium text-gray-500">Budget max (₹/kg)</label>
          <Input type="number" min="0" value={form.budgetMaxPerKg} onChange={(e) => set("budgetMaxPerKg", e.target.value)} />
        </div>
        <div className="space-y-1">
          <label className="text-xs font-medium text-gray-500">Max price (₹/kg ceiling)</label>
          <Input
            type="number"
            min="0"
            value={form.priceCeilingPerKg}
            onChange={(e) => set("priceCeilingPerKg", e.target.value)}
            placeholder={aiRec?.suggestedPricePerKg != null ? `AI suggestion: ₹${aiRec.suggestedPricePerKg}/kg — click Use ₹${aiRec.suggestedPricePerKg}/kg below` : "Enter maximum price or use AI price check"}
          />
          <p className="text-xs text-gray-500">
            {aiRec?.suggestedPricePerKg != null
              ? `AI suggested ₹${aiRec.suggestedPricePerKg}/kg. Review the result below and click its Use button to fill this field, or enter your own price.`
              : "Recommended: enter the product and delivery city, then click AI price check to get a price suggestion. You can also enter a price manually."}
          </p>
        </div>

        <div className="space-y-1">
          <label className="text-xs font-medium text-gray-500">RFQ deadline (closes)</label>
          <Input type="datetime-local" value={form.deadline} onChange={(e) => set("deadline", e.target.value)} />
        </div>
        <div className="space-y-1">
          <label className="text-xs font-medium text-gray-500">RFQ visibility</label>
          <select
            value={form.visibility}
            onChange={(e) => set("visibility", e.target.value)}
            className="h-11 w-full rounded-xl border border-slate-200 bg-white px-4 pr-10 text-sm text-slate-900 shadow-sm outline-none transition hover:border-slate-300 focus:border-emerald-500 focus:ring-4 focus:ring-emerald-500/10"
          >
            {VISIBILITY.map((v) => <option key={v} value={v}>{v[0].toUpperCase() + v.slice(1)}</option>)}
          </select>
        </div>

        <div className="space-y-2 sm:col-span-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <label className="text-xs font-medium text-gray-500">Delivery address *</label>
            <div className="flex flex-wrap gap-2">
              <Button type="button" variant="outline" size="sm" disabled={locationLoading} onClick={geocodeManualAddress}>
                <MapPin className="mr-1.5 h-4 w-4" />
                Find address on map
              </Button>
              <Button type="button" variant="outline" size="sm" disabled={locationLoading} onClick={useLiveLocation}>
                {locationLoading ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <LocateFixed className="mr-1.5 h-4 w-4" />}
                {locationLoading ? "Getting location…" : "Use my live location"}
              </Button>
            </div>
          </div>
          <div className="relative">
            <Input
              value={form.deliveryAddress}
              onFocus={() => setAddressFocused(true)}
              onBlur={() => window.setTimeout(() => setAddressFocused(false), 160)}
              onChange={(e) => setForm((current) => ({ ...current, deliveryAddress: e.target.value, deliveryLocation: null, deliveryCity: "", deliveryDistrict: "", deliveryState: "" }))}
              placeholder="Start typing street, locality, city or PIN code"
              autoComplete="off"
            />
            {addressFocused && addressSuggestions.length > 0 && (
              <div className="absolute z-40 mt-1 max-h-64 w-full overflow-auto rounded-lg border border-slate-200 bg-white p-1 shadow-xl">
                {addressSuggestions.map((match: any) => (
                  <button key={match.place_id} type="button" className="flex w-full items-start gap-2 rounded-md px-3 py-2 text-left text-sm hover:bg-emerald-50" onMouseDown={(event) => event.preventDefault()} onClick={() => applyAddressResult(match)}>
                    <MapPin className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" /><span>{match.display_name}</span>
                  </button>
                ))}
              </div>
            )}
          </div>
          <div className="grid gap-2 sm:grid-cols-3">
            <Input value={form.deliveryCity} onChange={(e) => set("deliveryCity", e.target.value)} placeholder="City / locality *" />
            <Input value={form.deliveryDistrict} onChange={(e) => set("deliveryDistrict", e.target.value)} placeholder="District *" />
            <Input value={form.deliveryState} onChange={(e) => set("deliveryState", e.target.value)} placeholder="State *" />
          </div>
          <p className="text-xs text-gray-500">
            Enter the complete address manually, choose Find address on map to save coordinates for distance routing, or use live location. Verify the address before publishing.
          </p>
          {form.deliveryLocation?.coordinates?.length === 2 && (
            <p className="flex items-center gap-1 text-xs text-emerald-700">
              <MapPin className="h-3.5 w-3.5" />
              GPS coordinates saved ({form.deliveryLocation.latitude.toFixed(5)}, {form.deliveryLocation.longitude.toFixed(5)}).
            </p>
          )}
        </div>
        <div className="space-y-1 sm:col-span-2">
          <label className="text-xs font-medium text-gray-500">Additional requirements</label>
          <Input value={form.notes} onChange={(e) => set("notes", e.target.value)} placeholder="Quality requirements, packaging, etc." />
        </div>

        {priceCheckProductName && (
          <div className="sm:col-span-2">
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={aiMutation.isPending}
              onClick={() => {
                setAiRec(null);
                aiMutation.mutate({
                  productName: priceCheckProductName,
                  city: form.deliveryCity.trim() || form.deliveryDistrict.trim() || undefined,
                  qualityGrade: form.qualityGrade || undefined,
                });
              }}
            >
              {aiMutation.isPending ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <Bot className="mr-1.5 h-4 w-4" />}
              AI price check
            </Button>
            {aiRec && (
              <div className="mt-2 space-y-2.5 rounded-lg border border-violet-200 bg-violet-50 p-3 text-sm text-violet-800">
                {aiRec.count === 0 ? (
                  <p>🤖 {aiRec.notes || "Not enough price data yet. Publish a budget range and farmers will bid."}</p>
                ) : (
                  <>
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-semibold">🤖 AI Price Intelligence</span>
                        <Badge variant="outline" className="border-violet-300 bg-white/60 text-xs capitalize text-violet-700">
                          {aiRec.source === "blended" ? "Market blend" : aiRec.source}
                          {aiRec.cityMatched ? " · your city" : ""}
                        </Badge>
                      </div>
                      <span className="rounded-full bg-violet-200/70 px-2 py-0.5 text-xs font-medium text-violet-800">
                        Confidence {aiRec.confidenceScore}%
                      </span>
                    </div>

                    <div className="rounded-lg bg-white/70 p-2.5">
                      <p className="flex items-center justify-between">
                        <span className="text-xs text-violet-700/80">Current market range</span>
                        <span className="font-medium">₹{aiRec.minPerKg} – ₹{aiRec.maxPerKg}/kg</span>
                      </p>
                      <p className="mt-1 flex items-center justify-between">
                        <span className="text-xs text-violet-700/80">Recommended RFQ range</span>
                        <span className="font-semibold text-violet-900">₹{aiRec.recommendedMin} – ₹{aiRec.recommendedMax}/kg</span>
                      </p>
                      <p className="mt-1 flex items-center justify-between">
                        <span className="text-xs text-violet-700/80">Suggested price</span>
                        <span className="text-base font-bold text-emerald-700">₹{aiRec.suggestedPricePerKg}/kg</span>
                      </p>
                    </div>

                    {aiRec.reasons?.length > 0 && (
                      <div>
                        <p className="text-xs font-semibold text-violet-700/80">Why?</p>
                        <ul className="mt-0.5 list-inside space-y-0.5 text-xs">
                          {aiRec.reasons.map((r: string) => (
                            <li key={r}>✓ {r}</li>
                          ))}
                        </ul>
                      </div>
                    )}

                    <p className="text-xs text-violet-700/80">{aiRec.notes}</p>

                    <div className="flex flex-wrap gap-2">
                      <Button
                        type="button"
                        size="sm"
                        onClick={() => {
                          set("priceCeilingPerKg", String(aiRec.recommendedMax));
                          set("budgetMinPerKg", String(aiRec.recommendedMin));
                          set("budgetMaxPerKg", String(aiRec.recommendedMax));
                        }}
                      >
                        Use budget ₹{aiRec.recommendedMin}–₹{aiRec.recommendedMax}/kg
                      </Button>
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        onClick={() => set("priceCeilingPerKg", String(aiRec.suggestedPricePerKg))}
                      >
                        Use ₹{aiRec.suggestedPricePerKg}/kg
                      </Button>
                    </div>
                  </>
                )}
              </div>
            )}
          </div>
        )}

        <div className="sm:col-span-2">
          <div className="flex flex-wrap items-center gap-3">
          <Button
            disabled={productLines.some((line) => !line.productName.trim() || !line.category || (form.recurring ? line.quantityPerDeliveryKg <= 0 : line.quantityKg <= 0)) || new Set(productLines.map((line) => line.productName.trim().toLowerCase())).size !== productLines.length || createMutation.isPending || (form.recurring && (!form.scheduleStartDate || !form.scheduleEndDate || form.scheduleEndDate < form.scheduleStartDate || !form.recurrenceFrequency || form.recurrenceInterval < 1)) || !form.deliveryCity.trim() || !form.deliveryDistrict.trim() || !form.deliveryState.trim() || !form.deliveryAddress.trim() || !form.deliveryLocation?.coordinates?.every(Number.isFinite) || !form.paymentTerms}
            onClick={() =>
              createMutation.mutate({
                ...form,
                productName: productLines[0].productName.trim(),
                category: productLines[0].category,
                products: productLines.map((line) => ({
                  productName: line.productName.trim(),
                  category: line.category,
                  unit: "kg",
                  quantityKg: form.recurring ? null : Number(line.quantityKg),
                  quantityPerDeliveryKg: form.recurring ? Number(line.quantityPerDeliveryKg) : null,
                  qualityGrade: form.qualityGrade,
                  priceCeilingPerKg: form.priceCeilingPerKg ? Number(form.priceCeilingPerKg) : null,
                  budgetMinPerKg: form.budgetMinPerKg !== "" ? Number(form.budgetMinPerKg) : null,
                  budgetMaxPerKg: form.budgetMaxPerKg !== "" ? Number(form.budgetMaxPerKg) : null,
                })),
                quantityKg: form.recurring ? null : Number(productLines[0].quantityKg),
                quantityPerWeekKg: form.recurring ? Number(productLines[0].quantityPerDeliveryKg) : null,
                priceCeilingPerKg: form.priceCeilingPerKg ? Number(form.priceCeilingPerKg) : null,
                budgetMinPerKg: form.budgetMinPerKg ? Number(form.budgetMinPerKg) : null,
                budgetMaxPerKg: form.budgetMaxPerKg ? Number(form.budgetMaxPerKg) : null,
                deadline: form.deadline ? new Date(form.deadline).toISOString() : null,
                recurrenceFrequency: form.recurring ? form.recurrenceFrequency : null,
                recurrenceInterval: Number.isInteger(Number(form.recurrenceInterval)) && Number(form.recurrenceInterval) >= 1 ? Number(form.recurrenceInterval) : 1,
                scheduleStartDate: form.recurring && form.scheduleStartDate ? new Date(form.scheduleStartDate).toISOString() : null,
                scheduleEndDate: form.recurring && form.scheduleEndDate ? new Date(form.scheduleEndDate).toISOString() : null,
                contractRequired: form.recurring,
                paymentTerms: form.paymentTerms,
                cancellationTerms: form.recurring ? form.cancellationTerms : null,
              })
            }
          >
            {createMutation.isPending ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Plus className="mr-2 h-4 w-4" />}
            Publish RFQ
          </Button>
          <Button
            type="button"
            variant="outline"
            disabled={createMutation.isPending}
            onClick={() => {
              setForm({ ...emptyForm });
              setProductLines([{ productName: "", category: "", quantityKg: 1, quantityPerDeliveryKg: 1 }]);
              setAiRec(null);
              setProductSuggestions([]);
              setActiveProductIndex(null);
              setAddressSuggestions([]);
              setAddressFocused(false);
              createMutation.reset();
              toast.success("Form cleared. You can create a new RFQ.");
            }}
          >
            Clear Form
          </Button>
          </div>
          {createMutation.isSuccess && (
            <p className="mt-2 text-sm text-emerald-700" role="status">
              RFQ published successfully. Your entered details are still here; clear the form when you are ready to create another RFQ.
            </p>
          )}
        </div>
      </CardContent>
    </Card>
  );
}
