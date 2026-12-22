"use client";

import Link from "next/link";
import { useMemo, useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import {
  CalendarClock,
  Plus,
  Loader2,
  CheckCircle2,
  Leaf,
  ShoppingBag,
  Trash2,
  Pause,
  Play,
  PackageCheck,
  Star,
  Truck,
  CalendarDays,
  ArrowRight,
  ShieldCheck,
  RefreshCw,
  Sprout,
  Apple,
  Carrot,
  Gift,
  ChevronRight,
} from "lucide-react";
import { api } from "../../lib/api/client";
import { cn, formatPrice } from "../../lib/utils";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../components/ui/card";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";
import { Badge } from "../../components/ui/badge";
import toast from "react-hot-toast";

interface BasketItem {
  productId: string;
  name: string;
  quantity: number;
  unit: string;
  unitPrice: number;
}

interface BasketPlan {
  id: string;
  name: string;
  description?: string;
  cadence: string;
  day: string;
  price: number;
  items: BasketItem[];
  farmerName: string;
  farmerId: string;
  status: "active" | "disabled";
  maxSubscribers: number;
  subscriberCount: number;
  deliveryMode: "delivery" | "pickup";
  rating?: number;
  distanceKm?: number;
  category?: string;
}

type PlanFilter = "all" | "vegetables" | "fruits" | "mixed" | "organic";

const filterOptions: { id: PlanFilter; label: string; Icon: typeof Leaf }[] = [
  { id: "all", label: "All Plans", Icon: ShoppingBag },
  { id: "vegetables", label: "Vegetables", Icon: Carrot },
  { id: "fruits", label: "Fruits", Icon: Apple },
  { id: "mixed", label: "Mixed", Icon: Gift },
  { id: "organic", label: "Organic", Icon: Sprout },
];

function getPlanCategory(plan: BasketPlan): PlanFilter {
  const text = `${plan.category || ""} ${plan.name || ""} ${plan.description || ""}`.toLowerCase();
  if (text.includes("organic")) return "organic";
  const names = (plan.items || []).map((item) => item.name.toLowerCase()).join(" ");
  const fruitWords = /fruit|apple|banana|mango|orange|grape|papaya|guava|watermelon|pineapple|pomegranate/;
  const vegetableWords = /vegetable|brinjal|tomato|potato|onion|carrot|beans|spinach|cabbage|cauliflower|okra|ladies finger/;
  const hasFruit = fruitWords.test(names);
  const hasVegetable = vegetableWords.test(names);
  if (text.includes("fruit") && !text.includes("vegetable")) return "fruits";
  if (text.includes("vegetable") && !text.includes("fruit")) return "vegetables";
  if (hasFruit && !hasVegetable) return "fruits";
  if (hasVegetable && !hasFruit) return "vegetables";
  return "mixed";
}

function getBasketItemImage(item: any): string | undefined {
  return item?.imageUrl || item?.image_url || item?.photoUrl || item?.photo_url ||
    item?.thumbnailUrl || item?.thumbnail || item?.image || item?.product?.imageUrl ||
    item?.product?.image_url || item?.product?.image;
}

function planArtwork(plan: BasketPlan | any) {
  const category = getPlanCategory(plan as BasketPlan);
  if (category === "fruits") return { emoji: "🍎 🍌 🍊 🍇", className: "from-amber-50 via-orange-50 to-yellow-100", image: "https://images.unsplash.com/photo-1610832958506-aa56368176cf?auto=format&fit=crop&w=900&q=85" };
  if (category === "organic") return { emoji: "🥬 🥕 🥦 🍅", className: "from-emerald-50 via-lime-50 to-green-100", image: "https://images.unsplash.com/photo-1540420773420-3366772f4999?auto=format&fit=crop&w=900&q=85" };
  if (category === "vegetables") return { emoji: "🥕 🥦 🍅 🥬", className: "from-green-50 via-emerald-50 to-lime-100", image: "https://images.unsplash.com/photo-1542838132-92c53300491e?auto=format&fit=crop&w=900&q=85" };
  return { emoji: "🥬 🍅 🍎 🥕", className: "from-lime-50 via-green-50 to-amber-100", image: "https://images.unsplash.com/photo-1542838132-92c53300491e?auto=format&fit=crop&w=900&q=85" };
}

function subscriptionArtwork(subscription: any, plans: BasketPlan[]) {
  const planId = String(subscription?.planId?._id || subscription?.planId || "");
  const plan = plans.find((candidate) => String(candidate.id) === planId) ||
    plans.find((candidate) => candidate.name === subscription?.planName);
  return planArtwork(plan || {
    name: subscription?.planName || "",
    description: subscription?.description || "",
    category: subscription?.category,
    items: Array.isArray(subscription?.items) ? subscription.items : [],
  });
}

function BasketProduceImage({ src, alt, className, fallbackEmoji = "🥬 🥕 🍅" }: {
  src: string;
  alt: string;
  className: string;
  fallbackEmoji?: string;
}) {
  const fallback = "https://images.pexels.com/photos/1300972/pexels-photo-1300972.jpeg?auto=compress&cs=tinysrgb&w=1000";
  return (
    <div className={cn("relative overflow-hidden bg-gradient-to-br from-emerald-50 to-lime-100", className)}>
      <div className="absolute inset-0 flex items-center justify-center text-3xl tracking-widest" aria-hidden="true">{fallbackEmoji}</div>
      <img
        src={src}
        alt={alt}
        loading="lazy"
        className="relative z-10 h-full w-full object-cover"
        onError={(event) => {
          const image = event.currentTarget;
          if (image.dataset.fallbackTried !== "true" && image.src !== fallback) {
            image.dataset.fallbackTried = "true";
            image.src = fallback;
          } else {
            image.style.display = "none";
          }
        }}
      />
    </div>
  );
}

export default function CustomerSubscriptionsPage() {
  const queryClient = useQueryClient();
  const [activeFilter, setActiveFilter] = useState<PlanFilter>("all");
  const [showCustomBuilder, setShowCustomBuilder] = useState(false);
  const [customItems, setCustomItems] = useState([{ name: "", category: "", quantityKg: "", qualityGrade: "standard" }]);
  const [customCadence, setCustomCadence] = useState<"weekly" | "biweekly" | "monthly">("weekly");
  const [customDay, setCustomDay] = useState("Saturday");
  const [customFamilySize, setCustomFamilySize] = useState("4");
  const [customDeliveryTime, setCustomDeliveryTime] = useState("6:00 AM – 9:00 AM");
  const [customAddressId, setCustomAddressId] = useState("");
  const [customDeliveryCity, setCustomDeliveryCity] = useState("");
  const [preferSameFarmers, setPreferSameFarmers] = useState(false);
  const [cancelTarget, setCancelTarget] = useState<{ id: string; name: string } | null>(null);

  const { data: plansData, isLoading: plansLoading, isError: plansError } = useQuery({
    queryKey: ["availableBasketPlans"],
    queryFn: () => api.get("/subscriptions/plans/available"),
    retry: 1,
  });

  const { data: subsData, isLoading } = useQuery({
    queryKey: ["customerSubscriptions"],
    queryFn: () => api.get("/subscriptions/me"),
    retry: 1,
    refetchInterval: 60_000,
    refetchOnWindowFocus: true,
  });

  const { data: addressData } = useQuery({
    queryKey: ["customerAddresses"],
    queryFn: () => api.get("/users/me/addresses"),
    retry: 1,
  });
  const { data: legacyWeeklyData } = useQuery({
    queryKey: ["legacyWeeklyBasketRequests"],
    queryFn: () => api.get("/bulk-orders/requests", { params: { status: "all" } }),
    retry: 1,
  });
  const customerAddresses = Array.isArray(addressData)
    ? addressData
    : addressData?.data?.addresses || addressData?.data || [];
  const legacyWeeklyRequests = (legacyWeeklyData?.data?.requests || [])
    .filter((request: any) => request.purchaseMode === "family_weekly" && !request.isRecurringBasketOrder);

  const availablePlans: BasketPlan[] = useMemo(() => {
    const payload = plansData?.data?.data ?? plansData?.data;
    const list = payload?.plans ?? plansData?.plans ?? payload ?? [];
    if (!Array.isArray(list)) return [];
    return list.map((plan: any) => ({ ...plan, id: plan._id || plan.id, items: Array.isArray(plan.items) ? plan.items : [] }));
  }, [plansData]);

  const apiSubs = useMemo(() => {
    const payload = subsData?.data?.data ?? subsData?.data;
    const list = payload?.subscriptions ?? payload ?? [];
    return Array.isArray(list) ? list : [];
  }, [subsData]);

  const subscribeMutation = useMutation({
    mutationFn: (planId: string) => api.post("/subscriptions", { planId }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["customerSubscriptions"] });
      queryClient.invalidateQueries({ queryKey: ["availableBasketPlans"] });
      toast.success("Basket subscribed! Farmers now have predictable demand from you.");
    },
    onError: (err: any) => toast.error(err?.message || "Failed to subscribe"),
  });

  const customBasketMutation = useMutation({
    mutationFn: (payload: any) => api.post("/subscriptions/custom", payload),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["customerSubscriptions"] });
      setShowCustomBuilder(false);
      setCustomItems([{ name: "", category: "", quantityKg: "", qualityGrade: "standard" }]);
      setPreferSameFarmers(false);
      toast.success("Your recurring basket has been created. The first weekly sourcing request will appear on its scheduled date.");
    },
    onError: (err: any) => toast.error(err?.message || "Failed to create custom weekly basket"),
  });

  const manageMutation = useMutation({
    mutationFn: ({ id, action }: { id: string; action: "pause" | "resume" | "cancel" }) =>
      api.post(`/subscriptions/${id}/${action}`),
    onSuccess: (_data: any, variables: { id: string; action: "pause" | "resume" | "cancel" }) => {
      queryClient.invalidateQueries({ queryKey: ["customerSubscriptions"] });
      if (variables.action === "cancel") setCancelTarget(null);
      toast.success(variables.action === "cancel" ? "Basket subscription cancelled" : variables.action === "pause" ? "Basket paused" : "Basket resumed");
    },
    onError: (err: any) => toast.error(err?.message || "Failed to update basket"),
  });

  const updateCustomItem = (index: number, patch: Partial<(typeof customItems)[number]>) =>
    setCustomItems((current) => current.map((item, itemIndex) => itemIndex === index ? { ...item, ...patch } : item));

  const submitCustomBasket = () => {
    const items = customItems
      .filter((item) => item.name.trim() && Number(item.quantityKg) > 0)
      .map((item) => ({
        name: item.name.trim(),
        category: item.category.trim() || undefined,
        quantityKg: Number(item.quantityKg),
        qualityGrade: item.qualityGrade,
      }));
    if (!items.length) {
      toast.error("Add at least one product and quantity to your basket.");
      return;
    }
    if (!customAddressId && !customDeliveryCity.trim()) {
      toast.error("Select a saved delivery address or enter your delivery city.");
      return;
    }
    customBasketMutation.mutate({
      items,
      cadence: customCadence,
      day: customCadence === "monthly" ? "1st of month" : customDay,
      preferSameFarmers,
      familySize: customFamilySize ? Number(customFamilySize) : undefined,
      deliveryTime: customDeliveryTime,
      deliveryAddressId: customAddressId || undefined,
      deliveryCity: customDeliveryCity.trim() || undefined,
    });
  };

  const mySubs = apiSubs.map((subscription: any) => ({
    ...subscription,
    id: subscription._id || subscription.id,
  }));
  const subscribedPlanIds = new Set(mySubs.filter((s: any) => s.status !== "cancelled").map((s: any) => String(s.planId?._id || s.planId)));
  const canSubscribe = availablePlans.filter((plan) => !subscribedPlanIds.has(String(plan.id)));
  const visiblePlans = canSubscribe.filter((plan) => activeFilter === "all" || getPlanCategory(plan) === activeFilter);
  const activeSubscription = mySubs.find((subscription: any) => subscription.status === "active") || mySubs.find((subscription: any) => subscription.status === "paused");
  const full = (plan: BasketPlan) => Number(plan.maxSubscribers || 0) > 0 && Number(plan.subscriberCount || 0) >= Number(plan.maxSubscribers);

  const itemLabel = (item: BasketItem) =>
    `${item.name}${item.quantity > 0 ? ` · ${item.quantity} ${item.unit}` : ""}`;

  return (
    <div className="subscription-workspace w-full min-w-0 space-y-4 pb-6 text-base">
      <div className="space-y-3">
        <div className="flex items-center gap-2 text-xs font-medium text-slate-500">
          <span className="text-emerald-700">Home</span><ChevronRight className="h-3 w-3" />
          <span className="text-slate-700">Farm Basket Subscriptions</span>
        </div>
        <div className="relative min-h-[150px] overflow-hidden rounded-2xl border border-emerald-100 bg-gradient-to-r from-white via-emerald-50 to-green-100 px-5 py-6 shadow-sm sm:px-7">
          <div className="relative z-10 max-w-3xl">
            <div className="flex items-center gap-3">
              <span className="flex h-16 w-16 shrink-0 items-center justify-center rounded-2xl bg-emerald-100 text-emerald-700">
                <ShoppingBag className="h-8 w-8" />
              </span>
              <div>
                <h1 className="text-2xl font-bold tracking-tight text-slate-900 sm:text-3xl">Farm Basket Subscriptions</h1>
                <p className="mt-1 max-w-2xl text-sm leading-6 text-slate-600">
                  Choose a farmer-created basket plan or build your own recurring weekly basket. AgriConnect smart-sources custom baskets from available farmers for each scheduled delivery.
                </p>
              </div>
            </div>
          </div>
          <div className="absolute inset-y-0 right-0 hidden w-[34%] overflow-hidden rounded-l-[5rem] sm:block">
            <img src="https://images.unsplash.com/photo-1542838132-92c53300491e?auto=format&fit=crop&w=1200&q=90" alt="Fresh seasonal vegetables from local farms" className="h-full w-full object-cover" />
            <div className="absolute inset-0 bg-gradient-to-r from-emerald-50/30 via-transparent to-transparent" />
          </div>
        </div>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-emerald-100 bg-white p-4 shadow-sm">
        <div>
          <h2 className="font-bold text-slate-900">Build My Own Weekly Basket</h2>
          <p className="mt-1 text-sm text-slate-500">Choose your own products and quantities for recurring delivery.</p>
        </div>
        <Button className="bg-emerald-700 hover:bg-emerald-800" onClick={() => setShowCustomBuilder((open) => !open)}>
          <Plus className="mr-2 h-4 w-4" />{showCustomBuilder ? "Close Basket Builder" : "Build My Basket"}
        </Button>
      </div>

      {showCustomBuilder && (
        <Card className="border-emerald-200 shadow-sm">
          <CardHeader className="bg-emerald-50/70">
            <CardTitle className="text-lg">Create Your Custom Recurring Basket</CardTitle>
            <CardDescription>Choose products, quantities, delivery schedule and address. The same basket repeats until you pause or cancel it.</CardDescription>
          </CardHeader>
          <CardContent className="space-y-4 p-4">
            <div className="space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <p className="text-sm font-semibold text-slate-800">Products and quantities</p>
                <Button size="sm" variant="outline" onClick={() => setCustomItems((items) => [...items, { name: "", category: "", quantityKg: "", qualityGrade: "standard" }])}>
                  <Plus className="mr-1 h-4 w-4" />Add Product
                </Button>
              </div>
              {customItems.map((item, index) => (
                <div key={index} className="grid gap-2 rounded-xl border border-slate-200 p-3 sm:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)_120px_110px_auto]">
                  <Input value={item.name} onChange={(event) => updateCustomItem(index, { name: event.target.value })} placeholder="Product name (e.g. Tomato)" />
                  <Input value={item.category} onChange={(event) => updateCustomItem(index, { category: event.target.value })} placeholder="Category (optional)" />
                  <Input type="number" min="0.1" step="0.1" value={item.quantityKg} onChange={(event) => updateCustomItem(index, { quantityKg: event.target.value })} placeholder="Qty (kg)" />
                  <select value={item.qualityGrade} onChange={(event) => updateCustomItem(index, { qualityGrade: event.target.value })} className="h-10 rounded-lg border border-input bg-background px-3 text-sm">
                    <option value="standard">Standard</option><option value="premium">Premium</option><option value="economy">Economy</option>
                  </select>
                  <Button type="button" size="icon" variant="ghost" disabled={customItems.length === 1} onClick={() => setCustomItems((items) => items.filter((_, itemIndex) => itemIndex !== index))} aria-label="Remove product row">
                    <Trash2 className="h-4 w-4 text-rose-600" />
                  </Button>
                </div>
              ))}
            </div>

            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
              <div className="space-y-1">
                <label className="text-xs font-semibold text-slate-600">Delivery frequency</label>
                <select value={customCadence} onChange={(event) => setCustomCadence(event.target.value as "weekly" | "biweekly" | "monthly")} className="h-10 w-full rounded-lg border border-input bg-background px-3 text-sm">
                  <option value="weekly">Every week</option><option value="biweekly">Every two weeks</option><option value="monthly">Monthly</option>
                </select>
              </div>
              {customCadence !== "monthly" && <div className="space-y-1">
                <label className="text-xs font-semibold text-slate-600">Preferred delivery day</label>
                <select value={customDay} onChange={(event) => setCustomDay(event.target.value)} className="h-10 w-full rounded-lg border border-input bg-background px-3 text-sm">
                  {["Monday","Tuesday","Wednesday","Thursday","Friday","Saturday","Sunday"].map((day) => <option key={day} value={day}>{day}</option>)}
                </select>
              </div>}
              <div className="space-y-1">
                <label className="text-xs font-semibold text-slate-600">Family size (optional)</label>
                <Input type="number" min="1" value={customFamilySize} onChange={(event) => setCustomFamilySize(event.target.value)} />
              </div>
              <div className="space-y-1">
                <label className="text-xs font-semibold text-slate-600">Delivery time slot</label>
                <select value={customDeliveryTime} onChange={(event) => setCustomDeliveryTime(event.target.value)} className="h-10 w-full rounded-lg border border-input bg-background px-3 text-sm">
                  {["6:00 AM – 9:00 AM","9:00 AM – 12:00 PM","12:00 PM – 3:00 PM","3:00 PM – 6:00 PM","6:00 PM – 9:00 PM"].map((slot) => <option key={slot} value={slot}>{slot}</option>)}
                </select>
              </div>
            </div>

            <div className="rounded-xl border border-emerald-100 bg-emerald-50/60 p-3">
              <label className="flex cursor-pointer items-start gap-3">
                <input
                  type="checkbox"
                  className="mt-0.5 h-4 w-4 rounded border-emerald-300 text-emerald-700 focus:ring-emerald-600"
                  checked={preferSameFarmers}
                  onChange={(event) => setPreferSameFarmers(event.target.checked)}
                />
                <span>
                  <span className="block text-sm font-semibold text-slate-800">Prefer the same farmers every week</span>
                  <span className="mt-1 block text-xs leading-5 text-slate-600">
                    AgriConnect will check your previous week's farmers first for each product. If they do not have enough matching stock, other eligible farmers will cover the remaining quantity.
                  </span>
                </span>
              </label>
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <div className="space-y-1">
                <label className="text-xs font-semibold text-slate-600">Saved delivery address</label>
                <select value={customAddressId} onChange={(event) => setCustomAddressId(event.target.value)} className="h-10 w-full rounded-lg border border-input bg-background px-3 text-sm">
                  <option value="">Choose saved address</option>
                  {customerAddresses.map((address: any) => <option key={address.id || address._id} value={String(address.id || address._id)}>
                    {[address.address_line1 || address.addressLine1, address.city, address.state, address.zip_code || address.zipCode].filter(Boolean).join(", ")}
                  </option>)}
                </select>
              </div>
              <div className="space-y-1">
                <label className="text-xs font-semibold text-slate-600">Or delivery city</label>
                <Input value={customDeliveryCity} onChange={(event) => setCustomDeliveryCity(event.target.value)} placeholder="e.g. Coimbatore" />
              </div>
            </div>
            <div className="rounded-xl border border-emerald-100 bg-emerald-50 p-3 text-sm text-emerald-900">
              <p className="font-semibold">How recurring smart sourcing works</p>
              <p className="mt-1 text-xs leading-5">At each scheduled cycle, AgriConnect checks live stock and distance, splits products across eligible farmers when required, and asks you to review and confirm the sourcing plan before stock is reserved.</p>
            </div>
            <div className="flex flex-wrap justify-end gap-2">
              <Button variant="outline" onClick={() => setShowCustomBuilder(false)}>Cancel</Button>
              <Button className="bg-emerald-700 hover:bg-emerald-800" disabled={customBasketMutation.isPending} onClick={submitCustomBasket}>
                {customBasketMutation.isPending ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <ShoppingBag className="mr-2 h-4 w-4" />}
                Create Recurring Basket
              </Button>
            </div>
          </CardContent>
        </Card>
      )}

      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
        {[
          { Icon: Truck, title: "Regular Delivery", detail: "On your chosen days" },
          { Icon: Leaf, title: "Farm Fresh", detail: "Direct from farmers" },
          { Icon: CalendarDays, title: "Flexible Plans", detail: "Weekly / Bi-weekly / Monthly" },
          { Icon: RefreshCw, title: "Modify Anytime", detail: "Pause, change or cancel" },
          { Icon: ShieldCheck, title: "Quality Assured", detail: "Fresh, safe and traceable" },
        ].map(({ Icon, title, detail }) => (
          <Card key={title} className="border-slate-200/80 shadow-sm">
            <CardContent className="flex items-center gap-3 p-3">
              <span className="flex h-11 w-11 shrink-0 items-center justify-center rounded-full bg-emerald-50 text-emerald-700"><Icon className="h-5 w-5" /></span>
              <div className="min-w-0"><p className="text-sm font-bold text-slate-900">{title}</p><p className="text-xs text-slate-500">{detail}</p></div>
            </CardContent>
          </Card>
        ))}
      </div>

      <div className="grid w-full min-w-0 items-start gap-4 xl:grid-cols-[minmax(0,1fr)_365px]">
        <section className="min-w-0">
          <div className="mb-4">
            <h2 className="text-xl font-bold text-slate-900">Choose Your Farm Basket Plan</h2>
            <div className="mt-3 flex flex-wrap gap-2">
              {filterOptions.map(({ id, label, Icon }) => (
                <button
                  key={id}
                  type="button"
                  onClick={() => setActiveFilter(id)}
                  className={cn(
                    "inline-flex h-10 items-center gap-2 rounded-full border px-4 text-sm font-semibold transition",
                    activeFilter === id
                      ? "border-emerald-700 bg-emerald-700 text-white shadow-sm"
                      : "border-slate-200 bg-white text-slate-700 hover:border-emerald-300 hover:bg-emerald-50",
                  )}
                >
                  <Icon className="h-4 w-4" />{label}
                </button>
              ))}
            </div>
          </div>

          {plansLoading ? (
            <div className="flex min-h-64 items-center justify-center rounded-2xl border border-slate-200 bg-white"><Loader2 className="h-8 w-8 animate-spin text-emerald-600" /></div>
          ) : plansError ? (
            <Card className="border-red-100"><CardContent className="py-12 text-center"><p className="font-semibold text-slate-800">Unable to load farm basket plans</p><p className="mt-1 text-sm text-slate-500">Please refresh the page and try again.</p></CardContent></Card>
          ) : visiblePlans.length === 0 ? (
            <Card className="border-dashed border-slate-300 shadow-none">
              <CardContent className="flex min-h-64 flex-col items-center justify-center px-5 text-center">
                <ShoppingBag className="h-10 w-10 text-slate-300" />
                <p className="mt-3 font-semibold text-slate-800">{canSubscribe.length === 0 ? "No new baskets available right now" : "No plans in this category"}</p>
                <p className="mt-1 max-w-md text-sm text-slate-500">Farmers publish basket plans as produce becomes available. Try another category or check back soon.</p>
                {activeFilter !== "all" && <Button variant="outline" className="mt-4" onClick={() => setActiveFilter("all")}>View all plans</Button>}
              </CardContent>
            </Card>
          ) : (
            <div className="grid min-w-0 grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
              {visiblePlans.map((plan, index) => {
                const artwork = planArtwork(plan);
                return (
                  <Card key={plan.id} className={cn("flex min-w-0 flex-col overflow-hidden rounded-2xl border-slate-200 bg-white shadow-[0_3px_12px_rgba(15,23,42,0.08)] transition hover:-translate-y-0.5 hover:shadow-lg", index === 0 && "border-emerald-400 ring-1 ring-emerald-100")}>
                    <div className="relative h-32 overflow-hidden sm:h-36">
                      <BasketProduceImage src={artwork.image} alt={`${plan.name} fresh produce`} className="h-full w-full" fallbackEmoji={artwork.emoji} />
                      {index === 0 && <Badge className="absolute left-2 top-2 z-20 border-emerald-200 bg-emerald-700 text-white">Most Popular</Badge>}
                      {getPlanCategory(plan) === "organic" && <Badge className="absolute right-3 top-3 z-20 bg-white text-emerald-800"><Leaf className="mr-1 h-3 w-3" /> Organic</Badge>}
                    </div>
                    <CardHeader className="space-y-1 p-3 pb-2">
                      <CardTitle className="text-[15px] font-extrabold leading-5">{plan.name}</CardTitle>
                      <CardDescription className="min-h-10 text-[13px] leading-[1.35rem] line-clamp-2">{plan.description || `A fresh farm basket from ${plan.farmerName || "a local farmer"}.`}</CardDescription>
                      <p className="flex items-center gap-1 text-xs text-slate-500">Farmer: <span className="font-semibold text-slate-700">{plan.farmerName || "Verified farmer"}</span>
                        {plan.rating ? <span className="ml-1 inline-flex items-center gap-0.5 text-amber-600"><Star className="h-3 w-3 fill-current" />{plan.rating.toFixed(1)}</span> : null}
                      </p>
                    </CardHeader>
                    <CardContent className="flex flex-1 flex-col gap-2 px-3 pb-3 pt-1">
                      <div className="flex max-h-24 flex-wrap gap-1.5 overflow-y-auto pr-1">{(plan.items || []).map((item, itemIndex) => <span key={item.productId || `${item.name}-${itemIndex}`} className="rounded-full bg-emerald-50 px-2 py-1 text-[11px] font-medium text-emerald-800">{item.name}{item.quantity ? ` · ${item.quantity} ${item.unit || ""}`.trim() : ""}</span>)}</div>
                      <div className="space-y-1.5 border-t border-slate-100 pt-2 text-[13px] text-slate-700">
                        <p className="flex items-center gap-2"><CalendarDays className="h-4 w-4 text-emerald-600" /> Delivery: {plan.cadence}{plan.day ? ` · ${plan.day}` : ""}</p>
                        <p className="flex items-center gap-2"><PackageCheck className="h-4 w-4 text-emerald-600" /> {(plan.items || []).length} varieties included</p>
                        <p className="flex items-center gap-2"><Truck className="h-4 w-4 text-emerald-600" /> {plan.deliveryMode === "pickup" ? "Farmer pickup" : "Home delivery"}</p>
                      </div>
                      <div className="mt-auto border-t border-slate-100 pt-2">
                        <div className="mb-3 flex items-end justify-between gap-2">
                          <span className="text-[22px] font-extrabold leading-7 text-emerald-700">{formatPrice(plan.price)}</span>
                          <span className="text-sm text-slate-500">/ {String(plan.cadence || "schedule").toLowerCase()}</span>
                        </div>
                        <Button className="h-9 w-full rounded-lg bg-emerald-700 px-2 text-[13px] font-bold text-white hover:bg-emerald-800" disabled={subscribeMutation.isPending || full(plan) || !plan.id} onClick={() => subscribeMutation.mutate(plan.id)}>
                          {subscribeMutation.isPending ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <ArrowRight className="mr-2 h-4 w-4" />}
                          {full(plan) ? "Basket Full" : "Subscribe Now"}
                        </Button>
                        {Number(plan.maxSubscribers || 0) > 0 && <p className="mt-2 text-center text-[11px] text-slate-400">{plan.subscriberCount || 0} / {plan.maxSubscribers} subscribers</p>}
                      </div>
                    </CardContent>
                  </Card>
                );
              })}
            </div>
          )}
        </section>

        <aside className="space-y-4">
          <Card className="overflow-hidden border-emerald-100 shadow-sm">
            <CardHeader className="bg-gradient-to-r from-emerald-50 to-green-50 p-4">
              <div className="flex items-center justify-between gap-2">
                <CardTitle className="flex items-center gap-2 text-lg"><ShoppingBag className="h-5 w-5 text-emerald-700" /> My Subscription</CardTitle>
                {activeSubscription ? <Badge className="bg-emerald-700 text-white">{activeSubscription.status === "active" ? "Active" : "Paused"}</Badge> : <Badge variant="secondary">No active plan</Badge>}
              </div>
            </CardHeader>
            <CardContent className="p-4">
              {isLoading ? <div className="flex justify-center py-5"><Loader2 className="h-6 w-6 animate-spin text-emerald-600" /></div> : activeSubscription ? (
                <div className="flex items-center gap-3">
                  <BasketProduceImage src={subscriptionArtwork(activeSubscription, availablePlans).image} alt={`${activeSubscription.planName || "Farm basket"} vegetables and produce`} className="h-16 w-16 shrink-0 rounded-xl" fallbackEmoji={subscriptionArtwork(activeSubscription, availablePlans).emoji} />
                  <div className="min-w-0 flex-1">
                    <p className="font-bold text-slate-900">{activeSubscription.planName || "Farm Basket"}</p>
                    {activeSubscription.status === "paused" ? <p className="mt-1 text-xs font-medium text-amber-700">No upcoming delivery while paused</p> : activeSubscription.nextDelivery ? <p className="mt-1 text-xs text-slate-600">Next delivery: {new Date(activeSubscription.nextDelivery).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" })}</p> : null}
                    <p className="mt-1 text-xs text-slate-500">Plan: {activeSubscription.cadence || "Recurring"} · {activeSubscription.farmerName || "Local farmer"}</p>
                  </div>
                </div>
              ) : (
                <div className="py-3 text-center">
                  <CalendarClock className="mx-auto h-8 w-8 text-slate-300" />
                  <p className="mt-2 text-sm font-semibold text-slate-700">No active subscription yet</p>
                  <p className="mt-1 text-xs text-slate-500">Choose a farmer-published basket to start regular deliveries.</p>
                </div>
              )}
              {mySubs.length > 0 && <Button variant="outline" className="mt-4 w-full" onClick={() => document.getElementById("my-subscriptions")?.scrollIntoView({ behavior: "smooth" })}>Manage my subscriptions <ChevronRight className="ml-1 h-4 w-4" /></Button>}
            </CardContent>
          </Card>

          <Card className="border-slate-200 shadow-sm">
            <CardHeader className="p-4 pb-2"><CardTitle className="flex items-center gap-2 text-base"><Gift className="h-5 w-5 text-emerald-700" /> Subscription Benefits</CardTitle></CardHeader>
            <CardContent className="space-y-3 p-4 pt-2">
              {["Fresh and seasonal produce", "Planned and reliable delivery", "Support local farmers", "Flexible pause and cancellation", "Traceable farm-to-home sourcing"].map((benefit) => (
                <p key={benefit} className="flex items-start gap-2 text-sm text-slate-700"><CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />{benefit}</p>
              ))}
            </CardContent>
          </Card>
        </aside>
      </div>

      <section id="my-subscriptions">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div><h2 className="text-lg font-bold text-slate-900">My Subscriptions</h2><p className="text-xs text-slate-500">Manage farmer-created plans and your custom recurring baskets.</p></div>
          <Badge variant="outline">{mySubs.length} subscription{mySubs.length === 1 ? "" : "s"}</Badge>
        </div>
        {isLoading ? <div className="flex justify-center py-8"><Loader2 className="h-7 w-7 animate-spin text-emerald-600" /></div> : mySubs.length === 0 ? (
          <Card className="border-dashed border-slate-300 shadow-none"><CardContent className="flex items-center gap-3 p-5"><ShoppingBag className="h-8 w-8 text-slate-300" /><div><p className="font-semibold text-slate-800">Your subscriptions will appear here</p><p className="text-sm text-slate-500">Subscribe to a farmer-created plan or build your own recurring weekly basket to manage its schedule here.</p></div></CardContent></Card>
        ) : (
          <div className="space-y-3">
            {mySubs.map((subscription: any) => {
              const cancelled = subscription.status === "cancelled";
              const paused = subscription.status === "paused";
              return (
                <Card key={subscription.id} className={cn("overflow-hidden rounded-2xl border-slate-200 bg-white shadow-sm", cancelled && "opacity-60")}>
                  <CardContent className="flex flex-col gap-4 p-3 sm:flex-row sm:items-center sm:gap-5 sm:px-5">
                    <div className="flex min-w-0 flex-1 items-center gap-3">
                      <BasketProduceImage src={subscriptionArtwork(subscription, availablePlans).image} alt={`${subscription.planName || "Farm basket"} vegetables and produce`} className="h-14 w-14 shrink-0 rounded-xl" fallbackEmoji={subscriptionArtwork(subscription, availablePlans).emoji} />
                      <div className="min-w-0">
                        <p className="truncate text-[15px] font-extrabold text-slate-900">{subscription.planName || "Farm Basket"}</p>
                        <p className="mt-1 text-xs text-slate-600">{subscription.isCustomBasket ? `Custom · Smart-sourced from nearby farmers${subscription.preferSameFarmers ? " · Same farmers preferred" : ""}` : subscription.farmerName || "Farmer plan"} · {subscription.cadence || "Recurring"} · {subscription.day || "Scheduled"} · {subscription.items?.length || 0} varieties</p>
                      </div>
                    </div>
                    <div className="flex flex-wrap items-center gap-3 border-t border-slate-100 pt-3 sm:border-l sm:border-t-0 sm:pl-5 sm:pt-0">
                      <div className="min-w-[130px]">
                        <p className="flex items-center gap-2 text-xs text-slate-500"><CalendarDays className="h-4 w-4 text-emerald-700" />Next Delivery</p>
                        <p className="pl-6 text-sm font-semibold text-slate-800">{paused ? "No upcoming delivery" : cancelled ? "Subscription cancelled" : subscription.nextDelivery ? new Date(subscription.nextDelivery).toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" }) : "To be scheduled"}</p>
                      </div>
                      <div className="min-w-[120px]">
                        <p className="flex items-center gap-2 text-xs text-slate-500"><Truck className="h-4 w-4 text-emerald-700" />Delivery Day</p>
                        <p className="pl-6 text-sm font-semibold text-slate-800">{subscription.day || "As per plan"}</p>
                      </div>
                      {subscription.isCustomBasket && (
                        <div className="min-w-[140px]">
                          <p className="text-xs text-slate-500">Weekly price</p>
                          <p className="text-sm font-semibold text-slate-800">Confirmed after sourcing</p>
                        </div>
                      )}
                      <Badge className="border-0 bg-emerald-100 px-3 py-1.5 text-xs font-bold text-emerald-800" variant="secondary">{paused ? "Paused" : cancelled ? "Cancelled" : "Active"}</Badge>
                    </div>
                    <div className="flex shrink-0 flex-wrap gap-2 sm:ml-auto">
                      {subscription.isCustomBasket && subscription.latestWeeklyRequest && (
                        <Link
                          href={subscription.latestWeeklyRequest.status === "cancelled"
                            ? `/bulk-orders/${subscription.latestWeeklyRequest.id}`
                            : subscription.latestWeeklyRequest.eventSourcingStatus === "confirmed"
                              ? `/bulk-orders/${subscription.latestWeeklyRequest.id}/tracking`
                              : `/bulk-orders/${subscription.latestWeeklyRequest.id}/sourcing`}
                          className="inline-flex h-9 items-center rounded-xl border border-emerald-200 px-3 text-xs font-semibold text-emerald-800 hover:bg-emerald-50"
                        >
                          {subscription.latestWeeklyRequest.status === "cancelled"
                            ? "View Latest Basket"
                            : subscription.latestWeeklyRequest.eventSourcingStatus === "confirmed"
                              ? "View This Week's Fulfillment"
                              : "Review This Week's Basket"}
                        </Link>
                      )}
                      {subscription.isCustomBasket && (subscription.weeklyRequests || []).length > 0 && (
                        <details className="basis-full rounded-xl border border-slate-200 bg-slate-50 p-3">
                          <summary className="cursor-pointer text-xs font-semibold text-slate-700">
                            Weekly basket history ({subscription.weeklyRequests.length})
                          </summary>
                          <div className="mt-2 space-y-2">
                            {subscription.weeklyRequests.map((weeklyRequest: any) => (
                              <div key={weeklyRequest.id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-white px-3 py-2">
                                <div>
                                  <p className="text-xs font-semibold text-slate-800">{weeklyRequest.requestNumber || "Weekly basket"}</p>
                                  <p className="text-[11px] text-slate-500">Delivery: {weeklyRequest.requestedDeliveryDate || "Scheduled"} · {String(weeklyRequest.status || "open").replace(/_/g, " ")}</p>
                                </div>
                                <Link
                                  href={weeklyRequest.status === "cancelled"
                                    ? `/bulk-orders/${weeklyRequest.id}`
                                    : weeklyRequest.eventSourcingStatus === "confirmed"
                                      ? `/bulk-orders/${weeklyRequest.id}/tracking`
                                      : `/bulk-orders/${weeklyRequest.id}/sourcing`}
                                  className="text-xs font-semibold text-emerald-700 hover:underline"
                                >
                                  View cycle
                                </Link>
                              </div>
                            ))}
                          </div>
                        </details>
                      )}
                      {!cancelled && <Button size="sm" variant="outline" className="rounded-xl" disabled={manageMutation.isPending} onClick={() => manageMutation.mutate({ id: subscription.id, action: paused ? "resume" : "pause" })}>{paused ? <Play className="mr-1 h-3.5 w-3.5" /> : <Pause className="mr-1 h-3.5 w-3.5" />}{paused ? "Resume" : "Pause"}</Button>}
                      {!cancelled && <Button size="sm" variant="outline" className="rounded-xl border-red-200 text-red-600 hover:bg-red-50" disabled={manageMutation.isPending} onClick={() => setCancelTarget({ id: subscription.id, name: subscription.planName || "Farm Basket" })}><Trash2 className="mr-1 h-3.5 w-3.5" />Cancel</Button>}
                    </div>
                  </CardContent>
                </Card>
              );
            })}
          </div>
        )}
      </section>

      {legacyWeeklyRequests.length > 0 && (
        <section className="space-y-3">
          <div>
            <h2 className="text-lg font-bold text-slate-900">Previous One-time Weekly Basket Requests</h2>
            <p className="text-xs text-slate-500">Older requests created before weekly baskets moved into recurring subscriptions. Their records and sourcing history are preserved here.</p>
          </div>
          <div className="space-y-2">
            {legacyWeeklyRequests.map((request: any) => (
              <Card key={request.id} className="border-slate-200">
                <CardContent className="flex flex-wrap items-center justify-between gap-3 p-4">
                  <div className="min-w-0">
                    <p className="font-semibold text-slate-900">{request.requestNumber || "Previous weekly basket"}</p>
                    <p className="mt-1 text-xs text-slate-600">{(request.items || []).map((item: any) => `${item.name} ${item.quantityKg} kg`).join(" · ")}</p>
                    <p className="mt-1 text-xs text-slate-500">Delivery: {request.requestedDeliveryDate} · {request.deliveryCity || request.deliveryAddress?.city || "Location not provided"}</p>
                  </div>
                  <div className="flex items-center gap-2">
                    <Badge variant="secondary">{String(request.status || "open").replace(/_/g, " ")}</Badge>
                    <Link href={request.eventSourcingStatus === "confirmed"
                      ? `/bulk-orders/${request.id}/tracking`
                      : `/bulk-orders/${request.id}/sourcing`}
                      className="inline-flex h-9 items-center rounded-lg border border-emerald-200 px-3 text-xs font-semibold text-emerald-800 hover:bg-emerald-50">
                      View history
                    </Link>
                  </div>
                </CardContent>
              </Card>
            ))}
          </div>
        </section>
      )}

      {cancelTarget && (
        <div className="fixed inset-0 z-[100] flex items-center justify-center bg-slate-950/50 p-4">
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="cancel-basket-title"
            aria-describedby="cancel-basket-description"
            className="w-full max-w-md rounded-2xl border border-slate-200 bg-white p-5 shadow-2xl"
          >
            <div className="flex items-start gap-3">
              <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-red-50 text-red-600">
                <Trash2 className="h-5 w-5" />
              </span>
              <div className="min-w-0">
                <h2 id="cancel-basket-title" className="text-lg font-bold text-slate-950">Cancel this basket subscription?</h2>
                <p className="mt-1 text-sm font-semibold text-slate-700">{cancelTarget.name}</p>
              </div>
            </div>
            <p id="cancel-basket-description" className="mt-4 text-sm leading-6 text-slate-600">
              Future recurring baskets will stop being generated. Existing orders will be handled according to their current fulfillment and payment status. A custom-basket fulfillment whose stock has already been reserved will continue.
            </p>
            <div className="mt-5 flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
              <Button
                type="button"
                variant="outline"
                disabled={manageMutation.isPending}
                onClick={() => setCancelTarget(null)}
              >
                Keep Subscription
              </Button>
              <Button
                type="button"
                className="bg-red-600 text-white hover:bg-red-700"
                disabled={manageMutation.isPending}
                onClick={() => manageMutation.mutate({ id: cancelTarget.id, action: "cancel" })}
              >
                {manageMutation.isPending ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Trash2 className="mr-2 h-4 w-4" />}
                Confirm Cancellation
              </Button>
            </div>
          </div>
        </div>
      )}

      <div className="overflow-hidden rounded-2xl border border-emerald-100 bg-gradient-to-r from-emerald-50 via-green-50 to-lime-50 px-5 py-5 sm:px-7">
        <div className="flex items-center gap-4">
          <span className="hidden text-4xl sm:block">🌱</span>
          <div><h2 className="text-lg font-bold text-emerald-950">Farm to Home, Regularly</h2><p className="mt-1 text-sm text-emerald-900/75">Subscribe to a farm basket and enjoy fresh, seasonal produce from local farmers on a schedule that works for you.</p></div>
          <span className="ml-auto hidden text-4xl sm:block">🏡</span>
        </div>
      </div>
    </div>
  );
}
