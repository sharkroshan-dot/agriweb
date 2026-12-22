"use client";

import { useMemo, useState } from "react";
import { useRouter } from "next/navigation";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Sparkles, Plus, Trash2, Loader2, Send, MapPin } from "lucide-react";
import { api } from "../../../lib/api/client";
import { Card, CardContent } from "../../../components/ui/card";
import { Button } from "../../../components/ui/button";
import { Input } from "../../../components/ui/input";
import toast from "react-hot-toast";

const purposes = ["Wedding", "Birthday", "Function", "Festival", "Family Event", "Restaurant / Hotel Supply", "Catering", "Retail / Resale", "Institutional Kitchen", "Community Kitchen", "Other"];
const timeSlots = ["6:00 AM – 9:00 AM", "9:00 AM – 12:00 PM", "12:00 PM – 3:00 PM", "3:00 PM – 6:00 PM", "6:00 PM – 9:00 PM"];
const grades = ["premium", "standard", "economy"];

interface ItemRow {
  name: string;
  category: string;
  quantityKg: string;
  qualityGrade: string;
}

export default function CreateBulkOrderPage() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const [buyerCategory, setBuyerCategory] = useState<"individual" | "event_organizer" | "business" | "institution">("event_organizer");
  const [organizationName, setOrganizationName] = useState("");
  const [organizationType, setOrganizationType] = useState("");
  const [purpose, setPurpose] = useState("");
  const [eventDate, setEventDate] = useState("");
  const [guestCount, setGuestCount] = useState("");
  const [deliveryDate, setDeliveryDate] = useState("");
  const [deliveryTime, setDeliveryTime] = useState(timeSlots[0]);
  const [deliveryCity, setDeliveryCity] = useState("");
  const [selectedAddress, setSelectedAddress] = useState("");
  const [budget, setBudget] = useState("");
  const [items, setItems] = useState<ItemRow[]>([{ name: "", category: "", quantityKg: "", qualityGrade: "standard" }]);

  const { data: addressesData } = useQuery({
    queryKey: ["customerAddresses"],
    queryFn: () => api.get("/users/me/addresses"),
  });
  const addresses = Array.isArray(addressesData) ? addressesData : addressesData?.data?.addresses || addressesData?.data || [];

  const addItem = () => setItems((current) => [...current, { name: "", category: "", quantityKg: "", qualityGrade: "standard" }]);
  const updateItem = (index: number, patch: Partial<ItemRow>) =>
    setItems((current) => current.map((item, itemIndex) => itemIndex === index ? { ...item, ...patch } : item));
  const removeItem = (index: number) => setItems((current) => current.filter((_, itemIndex) => itemIndex !== index));

  const createMutation = useMutation({
    mutationFn: (payload: any) => api.post("/bulk-orders/requests", payload),
    onSuccess: (res: any) => {
      const requestId = res?.data?.id || res?.data?.request?.id;
      queryClient.invalidateQueries({ queryKey: ["bulk", "requests"] });
      toast.success("Event / bulk request created. AgriConnect will start the appropriate sourcing and fulfillment workflow.");
      if (requestId) router.push(`/bulk-orders/${requestId}/sourcing`);
      else router.push("/bulk-orders");
    },
    onError: (err: any) => toast.error(err?.message || "Failed to create event / bulk request"),
  });

  const validItems = items.filter((item) => item.name.trim() && Number(item.quantityKg) > 0);
  const canSubmit =
    Boolean(purpose) &&
    Boolean(deliveryDate) &&
    validItems.length > 0 &&
    Boolean(selectedAddress || deliveryCity.trim()) &&
    !(["business", "institution"].includes(buyerCategory) && !organizationName.trim()) &&
    !createMutation.isPending;

  const submit = () => {
    const selected = addresses.find((address: any) => String(address.id || address._id) === selectedAddress);
    const payload: Record<string, any> = {
      requestType: buyerCategory === "business" || buyerCategory === "institution" ? "b2b" : "bulk_event",
      buyerCategory,
      organizationName: organizationName.trim() || undefined,
      organizationType: organizationType.trim() || undefined,
      purchaseMode: "event",
      purpose,
      eventDate: eventDate || undefined,
      guestCount: guestCount ? Number(guestCount) : undefined,
      requestedDeliveryDate: deliveryDate,
      requestedDeliveryTime: deliveryTime,
      deliveryCity: deliveryCity.trim() || selected?.city || "",
      items: validItems.map((item) => ({
        name: item.name.trim(),
        category: item.category.trim() || undefined,
        quantityKg: Number(item.quantityKg),
        qualityGrade: item.qualityGrade,
      })),
      budget: budget ? Number(budget) : undefined,
    };
    if (selected) payload.deliveryAddressId = String(selected.id || selected._id);
    createMutation.mutate(payload);
  };

  const urgentEventPreview = useMemo(() => {
    if (!deliveryDate) return false;
    const raw = String(deliveryTime || "");
    const match = raw.match(/(\d{1,2}:\d{2})\s*(AM|PM)/i);
    const delivery = new Date(`${deliveryDate}T00:00:00`);
    if (match) {
      const [hourText, minuteText] = match[1].split(":");
      let hour = Number(hourText);
      const minute = Number(minuteText);
      const period = match[2].toUpperCase();
      if (period === "PM" && hour !== 12) hour += 12;
      if (period === "AM" && hour === 12) hour = 0;
      delivery.setHours(hour, minute, 0, 0);
    }
    return delivery.getTime() - Date.now() <= 24 * 60 * 60 * 1000;
  }, [deliveryDate, deliveryTime]);

  return (
    <div className="mx-auto w-full max-w-[1600px] space-y-5 pb-8">
      <div className="flex items-center gap-2">
        <Sparkles className="h-6 w-6 text-violet-600" />
        <h1 className="text-2xl font-bold">Create Event / Bulk Order</h1>
      </div>
      <p className="text-sm text-gray-500">
        Place a one-time order for weddings, birthdays, functions, institutions, businesses or other special requirements. For recurring weekly baskets, use Farm Basket Subscriptions.
      </p>

      <Card className="border-violet-100">
        <CardContent className="space-y-3 p-4">
          <div>
            <p className="font-semibold text-slate-900">Who is placing this order?</p>
            <p className="text-xs text-slate-500">Choose the buyer type so the request follows the correct event or B2B sourcing workflow.</p>
          </div>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            {([
              ["individual", "Individual / Household", "Large one-time household or group purchase"],
              ["event_organizer", "Event Organizer", "Wedding, birthday, festival or function"],
              ["business", "Business Buyer", "Restaurant, hotel, caterer, retailer or processor"],
              ["institution", "Institution / Community", "School, college, hospital, hostel or community kitchen"],
            ] as const).map(([value, title, description]) => (
              <button
                key={value}
                type="button"
                onClick={() => { setBuyerCategory(value); if (value === "individual" && !purpose) setPurpose("Other"); }}
                className={`rounded-xl border p-3 text-left ${buyerCategory === value ? "border-violet-500 bg-violet-50" : "border-slate-200"}`}
              >
                <p className="font-semibold">{title}</p><p className="mt-1 text-xs text-slate-500">{description}</p>
              </button>
            ))}
          </div>
          {(buyerCategory === "business" || buyerCategory === "institution") && (
            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-1"><label className="text-sm font-medium">Organization name *</label><Input value={organizationName} onChange={(event) => setOrganizationName(event.target.value)} placeholder={buyerCategory === "business" ? "e.g. Green Leaf Hotel" : "e.g. ABC College"} /></div>
              <div className="space-y-1"><label className="text-sm font-medium">Organization type</label><Input value={organizationType} onChange={(event) => setOrganizationType(event.target.value)} placeholder={buyerCategory === "business" ? "Restaurant, hotel, caterer…" : "School, hospital, hostel…"} /></div>
            </div>
          )}
        </CardContent>
      </Card>

      <Card className="border-slate-200 shadow-sm">
        <CardContent className="space-y-5 p-6">
          <div className="space-y-2">
            <label className="text-sm font-medium text-gray-700">
              {buyerCategory === "business" ? "Business purchase purpose *" : buyerCategory === "institution" ? "Institutional purchase purpose *" : buyerCategory === "individual" ? "Purchase purpose *" : "What is the event for? *"}
            </label>
            <div className="flex flex-wrap gap-2">
              {purposes.map((itemPurpose) => (
                <button
                  key={itemPurpose}
                  type="button"
                  onClick={() => setPurpose(itemPurpose)}
                  className={`rounded-full px-4 py-2 text-sm font-medium transition-colors ${purpose === itemPurpose ? "bg-violet-600 text-white" : "bg-gray-100 text-gray-600 hover:bg-gray-200"}`}
                >
                  {itemPurpose}
                </button>
              ))}
            </div>
          </div>

          <div className="grid gap-4 sm:grid-cols-4">
            <div className="space-y-1">
              <label className="text-xs font-medium text-gray-500">Event date</label>
              <Input type="date" value={eventDate} onChange={(event) => setEventDate(event.target.value)} />
            </div>
            <div className="space-y-1">
              <label className="text-xs font-medium text-gray-500">Expected guests</label>
              <Input type="number" min="1" value={guestCount} onChange={(event) => setGuestCount(event.target.value)} placeholder="e.g. 500" />
            </div>
            <div className="space-y-1">
              <label className="text-xs font-medium text-gray-500">Delivery date *</label>
              <Input type="date" value={deliveryDate} onChange={(event) => setDeliveryDate(event.target.value)} />
            </div>
            <div className="space-y-1">
              <label className="text-xs font-medium text-gray-500">Delivery time</label>
              <select value={deliveryTime} onChange={(event) => setDeliveryTime(event.target.value)} className="h-11 w-full rounded-full border border-input bg-background px-4 text-sm">
                {timeSlots.map((slot) => <option key={slot} value={slot}>{slot}</option>)}
              </select>
            </div>
          </div>

          <div className="space-y-2">
            <label className="text-sm font-medium text-gray-700">Delivery location *</label>
            {addresses.length > 0 ? (
              <div className="space-y-2">
                <select value={selectedAddress} onChange={(event) => setSelectedAddress(event.target.value)} className="h-11 w-full rounded-full border border-input bg-background px-4 text-sm">
                  <option value="">Use a city below instead</option>
                  {addresses.map((address: any) => (
                    <option key={address.id || address._id} value={String(address.id || address._id)}>
                      {address.address_line1 || address.addressLine1}, {address.city}, {address.state} - {address.zip_code || address.zipCode}
                    </option>
                  ))}
                </select>
                <div className="flex items-center gap-2">
                  <MapPin className="h-4 w-4 shrink-0 text-gray-400" />
                  <Input value={deliveryCity} onChange={(event) => setDeliveryCity(event.target.value)} placeholder="or enter delivery city (e.g. Coimbatore)" />
                </div>
              </div>
            ) : (
              <div className="flex items-center gap-2">
                <MapPin className="h-4 w-4 shrink-0 text-gray-400" />
                <Input value={deliveryCity} onChange={(event) => setDeliveryCity(event.target.value)} placeholder="Delivery city (e.g. Coimbatore)" />
              </div>
            )}
          </div>

          <div className="space-y-3">
            <label className="text-sm font-medium text-gray-700">Products required *</label>
            {items.map((item, index) => (
              <div key={index} className="space-y-2 rounded-xl border p-3">
                <div className="grid gap-2 sm:grid-cols-2">
                  <Input value={item.name} onChange={(event) => updateItem(index, { name: event.target.value })} placeholder={`Product ${index + 1} (e.g. Tomato)`} />
                  <div className="flex gap-2">
                    <Input type="number" min="1" value={item.quantityKg} onChange={(event) => updateItem(index, { quantityKg: event.target.value })} placeholder="Qty (kg)" />
                    <select value={item.qualityGrade} onChange={(event) => updateItem(index, { qualityGrade: event.target.value })} className="h-11 rounded-full border border-input bg-background px-3 text-sm">
                      {grades.map((grade) => <option key={grade} value={grade}>{grade}</option>)}
                    </select>
                  </div>
                </div>
                <div className="flex items-center justify-between">
                  <Input value={item.category} onChange={(event) => updateItem(index, { category: event.target.value })} placeholder="Category (optional)" className="max-w-xs" />
                  {items.length > 1 && <Button variant="ghost" size="sm" onClick={() => removeItem(index)}><Trash2 className="h-4 w-4 text-gray-400" /></Button>}
                </div>
              </div>
            ))}
            <Button variant="outline" onClick={addItem}><Plus className="mr-2 h-4 w-4" /> Add Product</Button>
          </div>

          <div className="space-y-1">
            <label className="text-xs font-medium text-gray-500">Budget (₹, optional)</label>
            <Input type="number" min="0" value={budget} onChange={(event) => setBudget(event.target.value)} placeholder="e.g. 15000" />
          </div>

          <div className="rounded-xl border border-violet-100 bg-violet-50 p-4 text-sm">
            <div className="flex gap-3">
              <Send className="mt-0.5 h-5 w-5 shrink-0 text-violet-700" />
              <div>
                <p className="font-semibold text-violet-950">
                  {buyerCategory === "business" || buyerCategory === "institution"
                    ? "B2B / Institutional Sourcing"
                    : urgentEventPreview ? "Urgent Event — Smart Sourcing" : "Planned Event — Farmer Quotes"}
                </p>
                <p className="mt-1 text-violet-900">
                  {urgentEventPreview
                    ? "Delivery is within 24 hours. AgriConnect prioritizes nearby live stock, then moves each selected source portion through packing, collection, warehouse receipt and quality checks."
                    : "AgriConnect matches each product to eligible farmers. One product can be sourced from multiple farms; every portion is tracked through receipt, quality checks, consolidation and final delivery."}
                </p>
              </div>
            </div>
          </div>

          <Button size="lg" className="w-full bg-violet-700 hover:bg-violet-800" disabled={!canSubmit} onClick={submit}>
            {createMutation.isPending ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Send className="mr-2 h-4 w-4" />}
            {createMutation.isPending
              ? "Submitting Request..."
              : buyerCategory === "business" || buyerCategory === "institution"
                ? "Submit B2B Request"
                : "Submit Event / Bulk Request"}
          </Button>
        </CardContent>
      </Card>
    </div>
  );
}
