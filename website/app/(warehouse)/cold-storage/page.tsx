"use client";

import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle, ArrowUpFromLine, CalendarDays, ClipboardCheck,
  Eye, Package, Plus, Search, Snowflake, Thermometer, Trash2,
  X, RefreshCw, Zap
} from "lucide-react";
import { api } from "../../lib/api/client";
import { PageErrorState } from "../../components/common/page-state";

type ColdStorageItem = Record<string, any>;
type FormMode = "add" | "inspect" | "release" | "dispose" | "urgent" | null;

const initialForm = {
  productName: "",
  quantity: "",
  unit: "kg",
  condition: "losing_freshness",
  conditionNotes: "",
  storageType: "chilled",
  chamber: "",
  storageLocation: "",
  temperature: "",
  humidity: "",
  reviewDate: "",
  expectedExpiry: "",
};

const conditionLabels: Record<string, string> = {
  losing_freshness: "Losing freshness",
  slightly_soft: "Slightly soft",
  moisture_detected: "Moisture detected",
  short_shelf_life: "Short shelf life",
  other: "Other",
};

const statusLabels: Record<string, string> = {
  in_storage: "In Storage",
  released: "Released",
  disposed: "Disposed",
};

function displayDate(value?: string) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : date.toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" });
}

function numberValue(value: any) {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : 0;
}

function statusPill(status: string) {
  if (status === "released") return "border-sky-200 bg-sky-50 text-sky-700";
  if (status === "disposed" || status === "rejected") return "border-rose-200 bg-rose-50 text-rose-700";
  if (status === "needs_inspection" || status === "pending") return "border-amber-200 bg-amber-50 text-amber-800";
  return "border-emerald-200 bg-emerald-50 text-emerald-700";
}

function Field({ label, children, hint }: { label: string; children: React.ReactNode; hint?: string }) {
  return (
    <label className="block space-y-1.5">
      <span className="text-sm font-medium text-slate-700">{label}</span>
      {children}
      {hint ? <span className="block text-xs text-slate-500">{hint}</span> : null}
    </label>
  );
}

const inputClass = "w-full rounded-lg border border-slate-200 bg-white px-3 py-2.5 text-sm text-slate-900 outline-none transition focus:border-emerald-500 focus:ring-2 focus:ring-emerald-100";
const primaryButton = "inline-flex items-center justify-center gap-2 rounded-lg bg-emerald-700 px-4 py-2.5 text-sm font-semibold text-white shadow-sm transition hover:bg-emerald-800 disabled:cursor-not-allowed disabled:opacity-50";
const secondaryButton = "inline-flex items-center justify-center gap-2 rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm font-medium text-slate-700 transition hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-50";

export default function ColdStoragePage() {
  const queryClient = useQueryClient();
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState("all");
  const [selected, setSelected] = useState<ColdStorageItem | null>(null);
  const [mode, setMode] = useState<FormMode>(null);
  const [form, setForm] = useState(initialForm);
  const [inspection, setInspection] = useState({ inspectionStatus: "pending", condition: "losing_freshness", inspectionNotes: "" });
  const [actionForm, setActionForm] = useState({ quantity: "", notes: "", safetyConfirmed: false });
  const [errorMessage, setErrorMessage] = useState("");

  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: ["warehouseColdStorage"],
    queryFn: () => api.get("/warehouse/me/cold-storage?limit=100"),
  });

  const items: ColdStorageItem[] = useMemo(() => {
    const raw = data?.data?.coldStorage || data?.coldStorage || [];
    return Array.isArray(raw) ? raw : [];
  }, [data]);

  const activeItems = items.filter((item) => !["released", "disposed"].includes(String(item.status || "in_storage")));
  const needsInspection = activeItems.filter((item) => String(item.inspectionStatus || "pending") !== "approved");
  const quantityByUnit = activeItems.reduce((totals: Record<string, number>, item) => {
    const unit = String(item.unit || "kg");
    totals[unit] = (totals[unit] || 0) + numberValue(item.quantity);
    return totals;
  }, {});
  const quantitySummary = Object.entries(quantityByUnit).map(([unit, quantity]) => `${quantity.toLocaleString("en-IN", { maximumFractionDigits: 2 })} ${unit}`).join(" · ") || "0";
  const expiryApproaching = activeItems.filter((item) => {
    if (!item.expectedExpiry) return false;
    const days = (new Date(item.expectedExpiry).getTime() - Date.now()) / 86400000;
    return days >= 0 && days <= 3;
  }).length;

  const visibleItems = items.filter((item) => {
    const haystack = [item.storageCode, item.productName, item.condition, item.conditionNotes, item.chamber, item.storageLocation]
      .filter(Boolean).join(" ").toLowerCase();
    if (search && !haystack.includes(search.toLowerCase())) return false;
    if (filter === "active") return !["released", "disposed"].includes(String(item.status || "in_storage"));
    if (filter === "needs_inspection") return !["released", "disposed"].includes(String(item.status || "in_storage")) && String(item.inspectionStatus || "pending") !== "approved";
    if (filter === "released" || filter === "disposed") return String(item.status) === filter;
    return true;
  });

  const refresh = () => queryClient.invalidateQueries({ queryKey: ["warehouseColdStorage"] });

  const addMutation = useMutation({
    mutationFn: (payload: Record<string, any>) => api.post("/warehouse/me/cold-storage", payload),
    onSuccess: () => { setMode(null); setForm(initialForm); setErrorMessage(""); setSelected(null); void refresh(); },
    onError: (error: any) => setErrorMessage(error?.message || "Could not save the cold-storage entry."),
  });

  const updateMutation = useMutation({
    mutationFn: ({ id, payload }: { id: string; payload: Record<string, any> }) => api.patch(`/warehouse/me/cold-storage/${id}`, payload),
    onSuccess: (result: any) => {
      const updated = result?.data || result;
      if (updated?.id) setSelected(updated);
      setMode(null); setErrorMessage(""); void refresh();
    },
    onError: (error: any) => setErrorMessage(error?.message || "Could not update this cold-storage entry."),
  });

  const quantityMutation = useMutation({
    mutationFn: ({ id, action, payload }: { id: string; action: "release" | "dispose"; payload: Record<string, any> }) =>
      api.post(`/warehouse/me/cold-storage/${id}/${action}`, payload),
    onSuccess: (result: any) => {
      const updated = result?.data || result;
      if (updated?.id) setSelected(updated);
      setMode(null); setErrorMessage(""); setActionForm({ quantity: "", notes: "", safetyConfirmed: false }); void refresh();
    },
    onError: (error: any) => setErrorMessage(error?.message || "Could not update the stored quantity."),
  });

  const openAdd = () => { setForm(initialForm); setErrorMessage(""); setMode("add"); };
  const openInspect = (item: ColdStorageItem) => {
    setSelected(item);
    setInspection({
      inspectionStatus: item.inspectionStatus === "approved" ? "approved" : item.inspectionStatus === "rejected" ? "rejected" : "pending",
      condition: item.condition || "losing_freshness",
      inspectionNotes: item.inspectionNotes || "",
    });
    setErrorMessage("");
    setMode("inspect");
  };
  const openQuantityAction = (item: ColdStorageItem, action: "release" | "dispose" | "urgent") => {
    setSelected(item);
    setActionForm({ quantity: String(numberValue(item.quantity)), notes: "", safetyConfirmed: false });
    setErrorMessage("");
    setMode(action);
  };

  const submitAdd = (event: React.FormEvent) => {
    event.preventDefault();
    setErrorMessage("");
    addMutation.mutate({
      ...form,
      quantity: Number(form.quantity),
      temperature: form.temperature === "" ? null : Number(form.temperature),
      humidity: form.humidity === "" ? null : Number(form.humidity),
      reviewDate: form.reviewDate || null,
      expectedExpiry: form.expectedExpiry || null,
      inspectionStatus: "pending",
    });
  };

  const submitInspect = (event: React.FormEvent) => {
    event.preventDefault();
    if (!selected) return;
    updateMutation.mutate({
      id: String(selected.id || selected._id),
      payload: {
        condition: inspection.condition,
        inspectionStatus: inspection.inspectionStatus,
        inspectionNotes: inspection.inspectionNotes,
      },
    });
  };

  const submitQuantityAction = (event: React.FormEvent) => {
    event.preventDefault();
    if (!selected || !mode || !["release", "dispose", "urgent"].includes(mode)) return;
    const urgentRelease = mode === "urgent";
    quantityMutation.mutate({
      id: String(selected.id || selected._id),
      action: mode === "dispose" ? "dispose" : "release",
      payload: {
        quantity: Number(actionForm.quantity),
        notes: actionForm.notes,
        urgentRelease,
        safetyConfirmed: actionForm.safetyConfirmed,
      },
    });
  };

  const selectedStatus = selected?.status || "in_storage";
  const inspectionRejected = selected?.inspectionStatus === "rejected";

  if (isLoading) {
    return <div className="space-y-5"><div className="h-10 w-72 animate-pulse rounded-xl bg-slate-100" /><div className="grid gap-4 md:grid-cols-4">{[1, 2, 3, 4].map((item) => <div key={item} className="h-24 animate-pulse rounded-xl bg-slate-100" />)}</div><div className="h-96 animate-pulse rounded-2xl bg-slate-100" /></div>;
  }
  if (isError) return <PageErrorState title="Unable to load cold storage" description="Cold-storage records could not be loaded. Retry to fetch the latest entries." retry={() => { void refetch(); }} />;

  return (
    <div className="warehouse-cold-storage-page space-y-6">
      <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
        <div className="flex items-start gap-3">
          <div className="rounded-xl bg-emerald-50 p-3 text-emerald-700"><Snowflake className="h-7 w-7" /></div>
          <div>
            <h1 className="text-2xl font-bold tracking-tight text-slate-900">Cold Storage</h1>
            <p className="mt-1 max-w-3xl text-sm text-slate-600">Manually add products, check their condition and release them when suitable or urgently required.</p>
            <p className="mt-1 text-xs text-slate-500">No order or catalogue matching is required. Each saved entry is tracked separately.</p>
          </div>
        </div>
        <button type="button" onClick={openAdd} className={primaryButton}><Plus className="h-4 w-4" /> Add Product</button>
      </div>

      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <div className="rounded-xl border border-emerald-100 bg-emerald-50/70 p-4">
          <div className="flex items-center justify-between"><span className="text-sm text-slate-600">In storage</span><Package className="h-5 w-5 text-emerald-700" /></div>
          <div className="mt-2 text-2xl font-bold text-slate-900">{activeItems.length}</div><div className="mt-1 text-xs text-emerald-700">Separate manual entries</div>
        </div>
        <div className="rounded-xl border border-blue-100 bg-blue-50/70 p-4">
          <div className="flex items-center justify-between"><span className="text-sm text-slate-600">Quantity stored</span><Snowflake className="h-5 w-5 text-blue-700" /></div>
          <div className="mt-2 text-lg font-bold text-slate-900">{quantitySummary}</div><div className="mt-1 text-xs text-blue-700">Shown separately by unit</div>
        </div>
        <div className="rounded-xl border border-amber-100 bg-amber-50/70 p-4">
          <div className="flex items-center justify-between"><span className="text-sm text-slate-600">Needs inspection</span><AlertTriangle className="h-5 w-5 text-amber-700" /></div>
          <div className="mt-2 text-2xl font-bold text-slate-900">{needsInspection.length}</div><div className="mt-1 text-xs text-amber-700">Awaiting staff check</div>
        </div>
        <div className="rounded-xl border border-rose-100 bg-rose-50/70 p-4">
          <div className="flex items-center justify-between"><span className="text-sm text-slate-600">Expiry approaching</span><CalendarDays className="h-5 w-5 text-rose-700" /></div>
          <div className="mt-2 text-2xl font-bold text-slate-900">{expiryApproaching}</div><div className="mt-1 text-xs text-rose-700">Within 3 days</div>
        </div>
      </div>

      <div className="grid gap-5 2xl:grid-cols-[minmax(0,1fr)_310px]">
        <section className="min-w-0 space-y-4">
          <div className="flex flex-col gap-3 rounded-xl border border-slate-200 bg-white p-3 lg:flex-row lg:items-center">
            <div className="relative min-w-0 flex-1">
              <Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
              <input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search product or cold storage ID..." className={inputClass + " pl-9"} />
            </div>
            <select value={filter} onChange={(event) => setFilter(event.target.value)} className={inputClass + " lg:w-52"}>
              <option value="all">All entries</option><option value="active">In storage</option><option value="needs_inspection">Needs inspection</option><option value="released">Released</option><option value="disposed">Disposed</option>
            </select>
            <button type="button" onClick={() => { setSearch(""); setFilter("all"); }} className={secondaryButton}><RefreshCw className="h-4 w-4" /> Reset</button>
          </div>

          <div className="overflow-hidden rounded-xl border border-slate-200 bg-white">
            <div className="flex items-center justify-between border-b border-slate-200 px-4 py-3">
              <div><h2 className="font-semibold text-slate-900">Cold Storage Inventory</h2><p className="text-xs text-slate-500">Each row is one manually entered product batch.</p></div>
              <span className="rounded-full bg-slate-100 px-2.5 py-1 text-xs font-semibold text-slate-600">{visibleItems.length} records</span>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[760px] text-left text-sm">
                <thead className="bg-slate-50 text-xs font-semibold uppercase tracking-wide text-slate-500">
                  <tr><th className="px-4 py-3">Cold Storage ID</th><th className="px-4 py-3">Product</th><th className="px-4 py-3">Quantity</th><th className="px-4 py-3">Storage location</th><th className="px-4 py-3">Condition</th><th className="px-4 py-3">Status</th><th className="px-4 py-3">Actions</th></tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {visibleItems.map((item) => {
                    const id = String(item.id || item._id);
                    const isSelected = String(selected?.id || selected?._id || "") === id;
                    const itemStatus = String(item.status || "in_storage");
                    const inspectionPending = String(item.inspectionStatus || "pending") !== "approved";
                    const rejected = String(item.inspectionStatus || "") === "rejected";
                    return (
                      <tr key={id} onClick={() => setSelected(item)} className={"cursor-pointer align-top transition hover:bg-emerald-50/40 " + (isSelected ? "bg-emerald-50/70" : "")}>
                        <td className="px-4 py-4"><div className="inline-flex rounded-md border border-emerald-100 bg-emerald-50 px-2 py-1 text-xs font-bold text-emerald-800">{item.storageCode || id.slice(-8).toUpperCase()}</div><div className="mt-1 text-xs text-slate-500">{displayDate(item.addedDate || item.createdAt)}</div></td>
                        <td className="px-4 py-4"><div className="font-semibold text-slate-900">{item.productName || "Product not named"}</div>{item.variantName ? <div className="text-xs text-slate-500">{item.variantName}</div> : null}</td>
                        <td className="px-4 py-4 font-semibold text-slate-900">{numberValue(item.quantity).toLocaleString("en-IN", { maximumFractionDigits: 2 })} {item.unit || "kg"}</td>
                        <td className="px-4 py-4"><div className="font-medium capitalize text-slate-800">{String(item.storageType || "chilled").replace(/_/g, " ")}</div><div className="mt-1 text-xs text-slate-600">{item.temperature != null ? <><Thermometer className="mr-1 inline h-3 w-3" />{item.temperature}°C</> : "Temperature not recorded"}</div><div className="text-xs text-slate-500">{[item.chamber, item.storageLocation].filter(Boolean).join(" · ") || "Location not set"}</div></td>
                        <td className="px-4 py-4"><span className="inline-flex rounded-full border border-amber-200 bg-amber-50 px-2 py-1 text-xs font-medium text-amber-800">{conditionLabels[item.condition] || item.condition || "Not recorded"}</span>{item.conditionNotes ? <div className="mt-1 max-w-40 truncate text-xs text-slate-500">{item.conditionNotes}</div> : null}</td>
                        <td className="px-4 py-4"><span className={"inline-flex rounded-full border px-2 py-1 text-xs font-semibold " + statusPill(itemStatus)}>{statusLabels[itemStatus] || itemStatus}</span><div className="mt-1 text-xs text-slate-500">{rejected ? "Not safe for release" : inspectionPending && itemStatus === "in_storage" ? "Needs inspection" : item.inspectionStatus === "approved" ? "Checked: suitable" : "Pending check"}</div></td>
                        <td className="px-4 py-4"><div className="flex items-center gap-1.5">
                          <button type="button" title="View details" onClick={(event) => { event.stopPropagation(); setSelected(item); }} className="rounded-lg border border-slate-200 p-2 text-slate-600 hover:bg-slate-50"><Eye className="h-4 w-4" /></button>
                          {itemStatus === "in_storage" ? <button type="button" title="Check product" onClick={(event) => { event.stopPropagation(); openInspect(item); }} className="rounded-lg border border-amber-200 p-2 text-amber-700 hover:bg-amber-50"><ClipboardCheck className="h-4 w-4" /></button> : null}
                          {itemStatus === "in_storage" ? <button type="button" title="Release after check" disabled={inspectionPending || rejected} onClick={(event) => { event.stopPropagation(); openQuantityAction(item, "release"); }} className="rounded-lg border border-emerald-200 p-2 text-emerald-700 hover:bg-emerald-50 disabled:opacity-40"><ArrowUpFromLine className="h-4 w-4" /></button> : null}
                        </div></td>
                      </tr>
                    );
                  })}
                  {visibleItems.length === 0 ? <tr><td colSpan={7} className="px-6 py-14 text-center"><Snowflake className="mx-auto h-9 w-9 text-slate-300" /><p className="mt-3 font-semibold text-slate-700">No matching cold-storage entries</p><p className="mt-1 text-sm text-slate-500">Add a product or change the search and filters.</p></td></tr> : null}
                </tbody>
              </table>
            </div>
          </div>
        </section>

        <aside className="h-fit rounded-xl border border-slate-200 bg-white p-4">
          <div className="flex items-center gap-2 border-b border-slate-100 pb-3"><Snowflake className="h-5 w-5 text-emerald-700" /><h2 className="font-semibold text-slate-900">Entry Details</h2></div>
          {selected ? (
            <div className="space-y-3 pt-3">
              <div className="flex items-center justify-between gap-2"><span className="text-xs text-slate-500">Cold Storage ID</span><span className="text-xs font-bold text-slate-900">{selected.storageCode || String(selected.id || selected._id).slice(-8).toUpperCase()}</span></div>
              {[
                ["Product", selected.productName || "—"],
                ["Quantity", numberValue(selected.quantity) + " " + (selected.unit || "kg")],
                ["Storage", String(selected.storageType || "chilled").replace(/_/g, " ")],
                ["Temperature", selected.temperature != null ? selected.temperature + "°C" : "—"],
                ["Location", [selected.chamber, selected.storageLocation].filter(Boolean).join(" · ") || "—"],
                ["Condition", conditionLabels[selected.condition] || selected.condition || "—"],
                ["Next check", displayDate(selected.reviewDate)],
                ["Expected expiry", displayDate(selected.expectedExpiry)],
              ].map(([label, value]) => <div key={label} className="flex items-start justify-between gap-3 text-sm"><span className="text-slate-500">{label}</span><span className="max-w-[58%] break-words text-right font-medium text-slate-800">{value}</span></div>)}
              <div className="border-t border-slate-100 pt-3">
                <div className="mb-2 text-xs text-slate-500">Condition check</div>
                <span className={"inline-flex rounded-full border px-2.5 py-1 text-xs font-semibold " + statusPill(selected.inspectionStatus === "approved" ? "approved" : selected.inspectionStatus || "pending")}>{selected.inspectionStatus === "approved" ? "Suitable" : selected.inspectionStatus === "rejected" ? "Not safe" : "Not checked"}</span>
                {selected.inspectionNotes ? <p className="mt-2 rounded-lg bg-slate-50 p-2 text-xs text-slate-600">{selected.inspectionNotes}</p> : null}
              </div>
              {selectedStatus === "in_storage" ? <div className="space-y-2 border-t border-slate-100 pt-3">
                <button type="button" onClick={() => openInspect(selected)} className={primaryButton + " w-full"}><ClipboardCheck className="h-4 w-4" /> Check Product</button>
                <button type="button" disabled={selected.inspectionStatus !== "approved" || inspectionRejected} onClick={() => openQuantityAction(selected, "release")} className={secondaryButton + " w-full border-emerald-200 text-emerald-800"}><ArrowUpFromLine className="h-4 w-4" /> Release After Check</button>
                <button type="button" disabled={inspectionRejected} onClick={() => openQuantityAction(selected, "urgent")} className={secondaryButton + " w-full border-amber-300 text-amber-900"}><Zap className="h-4 w-4" /> Urgent Release</button>
                {inspectionRejected ? <p className="text-xs text-rose-700">This product was marked not safe. Release is blocked.</p> : <p className="text-xs text-slate-500">Urgent release still requires staff to confirm the product is safe and record a reason.</p>}
                <button type="button" onClick={() => openQuantityAction(selected, "dispose")} className={secondaryButton + " w-full border-rose-200 text-rose-700 hover:bg-rose-50"}><Trash2 className="h-4 w-4" /> Dispose Product</button>
              </div> : <div className="rounded-lg bg-slate-50 p-3 text-xs text-slate-600">This entry is {selectedStatus}. Its record remains available for review.</div>}
            </div>
          ) : (
            <div className="py-10 text-center"><Eye className="mx-auto h-8 w-8 text-slate-300" /><p className="mt-2 text-sm font-medium text-slate-700">Select a product</p><p className="mt-1 text-xs text-slate-500">View its condition and storage details.</p></div>
          )}
        </aside>
      </div>

      {mode ? (
        <div className="fixed inset-0 z-50 flex items-center justify-center overflow-y-auto bg-slate-950/50 p-4" role="dialog" aria-modal="true">
          <div className="my-6 w-full max-w-2xl overflow-hidden rounded-2xl bg-white shadow-2xl">
            <div className="flex items-start justify-between border-b border-slate-200 px-5 py-4">
              <div><h2 className="text-lg font-bold text-slate-900">{mode === "add" ? "Add Product to Cold Storage" : mode === "inspect" ? "Check Product Condition" : mode === "urgent" ? "Urgent Release" : mode === "release" ? "Release Product" : "Dispose Product"}</h2><p className="mt-1 text-sm text-slate-500">{mode === "add" ? "Enter the product details manually." : selected?.storageCode || selected?.productName || "Selected entry"}</p></div>
              <button type="button" onClick={() => { setMode(null); setErrorMessage(""); }} className="rounded-lg p-2 text-slate-500 hover:bg-slate-100"><X className="h-5 w-5" /></button>
            </div>

            {mode === "add" ? (
              <form onSubmit={submitAdd} className="max-h-[75vh] space-y-5 overflow-y-auto p-5">
                <div><h3 className="mb-3 text-sm font-semibold text-slate-900">Product details</h3><div className="grid gap-3 sm:grid-cols-2">
                  <Field label="Product name *"><input required minLength={2} value={form.productName} onChange={(e) => setForm({ ...form, productName: e.target.value })} className={inputClass} placeholder="e.g. Tomato" /></Field>
                  <Field label="Quantity *"><input required min="0.01" step="0.01" type="number" value={form.quantity} onChange={(e) => setForm({ ...form, quantity: e.target.value })} className={inputClass} placeholder="0.00" /></Field>
                  <Field label="Unit"><select value={form.unit} onChange={(e) => setForm({ ...form, unit: e.target.value })} className={inputClass}><option value="kg">Kilogram (kg)</option><option value="piece">Pieces</option><option value="crate">Crates</option><option value="box">Boxes</option><option value="bag">Bags</option></select></Field>
                  <Field label="Product condition *"><select required value={form.condition} onChange={(e) => setForm({ ...form, condition: e.target.value })} className={inputClass}><option value="losing_freshness">Losing freshness</option><option value="slightly_soft">Slightly soft</option><option value="moisture_detected">Moisture detected</option><option value="short_shelf_life">Short shelf life</option><option value="other">Other</option></select></Field>
                  <Field label="Condition notes"><input value={form.conditionNotes} onChange={(e) => setForm({ ...form, conditionNotes: e.target.value })} className={inputClass} placeholder="What did you notice?" /></Field>
                </div></div>
                <div className="border-t border-slate-100 pt-4"><h3 className="mb-3 text-sm font-semibold text-slate-900">Storage information</h3><div className="grid gap-3 sm:grid-cols-2">
                  <Field label="Storage type"><select value={form.storageType} onChange={(e) => setForm({ ...form, storageType: e.target.value })} className={inputClass}><option value="chilled">Chilled</option><option value="refrigerated">Refrigerated</option><option value="frozen">Frozen</option><option value="controlled_atmosphere">Controlled atmosphere</option></select></Field>
                  <Field label="Chamber"><input value={form.chamber} onChange={(e) => setForm({ ...form, chamber: e.target.value })} className={inputClass} placeholder="e.g. Chamber A" /></Field>
                  <Field label="Rack / location"><input value={form.storageLocation} onChange={(e) => setForm({ ...form, storageLocation: e.target.value })} className={inputClass} placeholder="e.g. Rack A-01" /></Field>
                  <Field label="Actual temperature (°C)"><input type="number" step="0.1" value={form.temperature} onChange={(e) => setForm({ ...form, temperature: e.target.value })} className={inputClass} placeholder="Optional" /></Field>
                  <Field label="Humidity (%)"><input type="number" min="0" max="100" step="0.1" value={form.humidity} onChange={(e) => setForm({ ...form, humidity: e.target.value })} className={inputClass} placeholder="Optional" /></Field>
                  <Field label="Next check date"><input type="date" value={form.reviewDate} onChange={(e) => setForm({ ...form, reviewDate: e.target.value })} className={inputClass} /></Field>
                  <Field label="Expected expiry"><input type="date" value={form.expectedExpiry} onChange={(e) => setForm({ ...form, expectedExpiry: e.target.value })} className={inputClass} /></Field>
                </div></div>
                <div className="flex flex-col-reverse gap-2 border-t border-slate-100 pt-4 sm:flex-row sm:justify-end">
                  <button type="button" onClick={() => setMode(null)} className={secondaryButton}>Cancel</button>
                  <button type="submit" disabled={addMutation.isPending} className={primaryButton}><Snowflake className="h-4 w-4" /> {addMutation.isPending ? "Saving..." : "Save in Cold Storage"}</button>
                </div>
              </form>
            ) : mode === "inspect" ? (
              <form onSubmit={submitInspect} className="space-y-4 p-5">
                <div className="rounded-lg bg-slate-50 p-3 text-sm"><div className="font-semibold text-slate-900">{selected?.productName || "Selected product"} · {numberValue(selected?.quantity)} {selected?.unit || "kg"}</div><div className="text-xs text-slate-500">Cold Storage ID: {selected?.storageCode}</div></div>
                <Field label="Condition check"><select value={inspection.inspectionStatus} onChange={(e) => setInspection({ ...inspection, inspectionStatus: e.target.value })} className={inputClass}><option value="approved">Suitable for release</option><option value="pending">Keep in cold storage / check later</option><option value="rejected">Not safe – do not release</option></select></Field>
                <Field label="Current condition"><select value={inspection.condition} onChange={(e) => setInspection({ ...inspection, condition: e.target.value })} className={inputClass}><option value="losing_freshness">Losing freshness</option><option value="slightly_soft">Slightly soft</option><option value="moisture_detected">Moisture detected</option><option value="short_shelf_life">Short shelf life</option><option value="other">Other</option></select></Field>
                <Field label="Inspection notes"><textarea rows={3} value={inspection.inspectionNotes} onChange={(e) => setInspection({ ...inspection, inspectionNotes: e.target.value })} className={inputClass} placeholder="What did you check?" /></Field>
                {inspection.inspectionStatus === "rejected" ? <p className="rounded-lg bg-rose-50 p-3 text-xs text-rose-800">This product will be blocked from both normal and urgent release.</p> : null}
                {errorMessage ? <p className="rounded-lg bg-rose-50 p-3 text-sm text-rose-700">{errorMessage}</p> : null}
                <div className="flex justify-end gap-2 border-t border-slate-100 pt-4"><button type="button" onClick={() => setMode(null)} className={secondaryButton}>Cancel</button><button type="submit" disabled={updateMutation.isPending} className={primaryButton}><ClipboardCheck className="h-4 w-4" /> {updateMutation.isPending ? "Saving..." : "Save Condition Check"}</button></div>
              </form>
            ) : (
              <form onSubmit={submitQuantityAction} className="space-y-4 p-5">
                <div className="rounded-lg bg-slate-50 p-3 text-sm"><div className="font-semibold text-slate-900">{selected?.productName || "Selected product"}</div><div className="text-xs text-slate-500">Remaining: {numberValue(selected?.quantity)} {selected?.unit || "kg"}</div></div>
                {mode === "urgent" ? <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900"><div className="font-semibold">Urgent delivery release</div><p className="mt-1 text-xs">Urgency does not override food safety. Check the product now and release only if it is safe and fit for delivery.</p></div> : null}
                <Field label={mode === "dispose" ? "Quantity to dispose *" : "Quantity to release *"}><input required type="number" min="0.01" max={numberValue(selected?.quantity)} step="0.01" value={actionForm.quantity} onChange={(e) => setActionForm({ ...actionForm, quantity: e.target.value })} className={inputClass} /></Field>
                {mode === "urgent" ? <label className="flex items-start gap-2 rounded-lg border border-slate-200 p-3 text-sm text-slate-700"><input type="checkbox" checked={actionForm.safetyConfirmed} onChange={(e) => setActionForm({ ...actionForm, safetyConfirmed: e.target.checked })} className="mt-0.5" /><span>I checked this product and confirm it is safe and fit for delivery.</span></label> : null}
                <Field label={mode === "dispose" ? "Disposal reason *" : mode === "urgent" ? "Urgent delivery reason *" : "Release notes"}><textarea rows={3} required={mode === "dispose" || mode === "urgent"} value={actionForm.notes} onChange={(e) => setActionForm({ ...actionForm, notes: e.target.value })} className={inputClass} placeholder={mode === "dispose" ? "Why is this product being disposed?" : mode === "urgent" ? "Why must this product be released urgently?" : "Optional notes..."} /></Field>
                {errorMessage ? <p className="rounded-lg bg-rose-50 p-3 text-sm text-rose-700">{errorMessage}</p> : null}
                <div className="flex justify-end gap-2 border-t border-slate-100 pt-4"><button type="button" onClick={() => setMode(null)} className={secondaryButton}>Cancel</button><button type="submit" disabled={quantityMutation.isPending || (mode === "urgent" && !actionForm.safetyConfirmed) || (mode === "urgent" && !actionForm.notes.trim())} className={mode === "dispose" ? secondaryButton + " border-rose-200 text-rose-700" : primaryButton}>{quantityMutation.isPending ? "Saving..." : mode === "dispose" ? "Confirm Disposal" : mode === "urgent" ? "Confirm Urgent Release" : "Confirm Release"}</button></div>
              </form>
            )}
            {mode === "add" && errorMessage ? <div className="px-5 pb-4"><p className="rounded-lg bg-rose-50 p-3 text-sm text-rose-700">{errorMessage}</p></div> : null}
          </div>
        </div>
      ) : null}
    </div>
  );
}
