"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useSession } from "next-auth/react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Bell,
  Building2,
  Check,
  ChevronRight,
  CreditCard,
  FileText,
  Globe,
  Mail,
  MessageSquare,
  Monitor,
  Moon,
  Save,
  Smartphone,
  Store,
  Sun,
  Truck,
  Users,
} from "lucide-react";
import toast from "react-hot-toast";
import { api } from "../../../lib/api/client";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../../components/ui/card";
import { Button } from "../../../components/ui/button";
import { Badge } from "../../../components/ui/badge";

type BusinessSettings = {
  notifications: Record<string, boolean>;
  channels: Record<string, boolean>;
  preferences: { language: string; theme: string };
};

const defaultSettings: BusinessSettings = {
  notifications: {
    newRfqMatches: true,
    quoteAccepted: true,
    orderUpdates: true,
    deliveryUpdates: true,
    paymentUpdates: true,
    supplierMessages: true,
  },
  channels: {
    email: true,
    sms: true,
    push: true,
  },
  preferences: {
    language: "en",
    theme: "system",
  },
};

const notificationOptions = [
  { key: "newRfqMatches", label: "New RFQ activity", description: "Updates when farmers respond to your RFQs or new matching supply becomes available.", icon: FileText },
  { key: "quoteAccepted", label: "Quote decisions", description: "Know when a farmer accepts, declines or updates a quotation.", icon: Check },
  { key: "orderUpdates", label: "Order updates", description: "Updates when B2B orders are confirmed, prepared or ready for pickup.", icon: Building2 },
  { key: "deliveryUpdates", label: "Delivery updates", description: "Pickup, warehouse transfer and delivery progress for your business orders.", icon: Truck },
  { key: "paymentUpdates", label: "Payment updates", description: "Payment confirmations, pending balances and invoice updates.", icon: CreditCard },
  { key: "supplierMessages", label: "Supplier messages", description: "Messages from farmers and AgriConnect operations.", icon: MessageSquare },
];

function Toggle({ checked, onChange, label }: { checked: boolean; onChange: (value: boolean) => void; label: string }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      onClick={() => onChange(!checked)}
      className="settings-modern-switch focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-emerald-500 focus-visible:ring-offset-2"
      style={{
        display: "inline-flex",
        alignItems: "center",
        justifyContent: checked ? "flex-end" : "flex-start",
        width: 44,
        minWidth: 44,
        maxWidth: 44,
        height: 24,
        minHeight: 24,
        maxHeight: 24,
        flexShrink: 0,
        padding: 2,
        boxSizing: "border-box",
        border: 0,
        borderRadius: 9999,
        backgroundColor: checked ? "#059669" : "#cbd5e1",
        cursor: "pointer",
        transition: "background-color 180ms ease",
        verticalAlign: "middle",
      }}
    >
      <span
        aria-hidden="true"
        style={{
          display: "block",
          width: 20,
          minWidth: 20,
          height: 20,
          borderRadius: "50%",
          backgroundColor: "#ffffff",
          boxShadow: "0 1px 3px rgba(15, 23, 42, 0.25)",
          transition: "transform 180ms ease",
        }}
      />
    </button>
  );
}

export default function BusinessSettingsPage() {
  const { data: session } = useSession();
  const queryClient = useQueryClient();
  const accessToken = (session as any)?.accessToken;
  const [settings, setSettings] = useState<BusinessSettings>(defaultSettings);
  const [saving, setSaving] = useState(false);

  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: ["businessSettings"],
    queryFn: () => api.get("/settings/mine"),
    enabled: Boolean(accessToken),
    retry: false,
  });

  const savedSettings = useMemo(() => {
    const raw = data?.data || {};
    return {
      notifications: { ...defaultSettings.notifications, ...(raw.notifications || {}) },
      channels: { ...defaultSettings.channels, ...(raw.channels || {}) },
      preferences: { ...defaultSettings.preferences, ...(raw.preferences || {}) },
    } as BusinessSettings;
  }, [data]);

  useEffect(() => {
    if (data) setSettings(savedSettings);
  }, [data, savedSettings]);

  const setNotification = (key: string, value: boolean) => {
    setSettings((current) => ({
      ...current,
      notifications: { ...current.notifications, [key]: value },
    }));
  };

  const setChannel = (key: string, value: boolean) => {
    setSettings((current) => ({
      ...current,
      channels: { ...current.channels, [key]: value },
    }));
  };

  const saveSettings = async () => {
    setSaving(true);
    try {
      await api.put("/settings/mine", settings);
      await queryClient.invalidateQueries({ queryKey: ["businessSettings"] });
      await refetch();
      toast.success("Business settings saved successfully.");
    } catch (error: any) {
      toast.error(error?.message || "Could not save business settings.");
    } finally {
      setSaving(false);
    }
  };

  const resetSettings = () => {
    setSettings(savedSettings);
    toast.success("Unsaved changes were discarded.");
  };

  if (isLoading) {
    return (
      <div className="space-y-5">
        <div className="h-28 animate-pulse rounded-2xl bg-emerald-50" />
        <div className="h-64 animate-pulse rounded-2xl bg-slate-100" />
        <div className="h-64 animate-pulse rounded-2xl bg-slate-100" />
      </div>
    );
  }

  if (isError) {
    return (
      <div className="rounded-2xl border border-rose-200 bg-white p-6">
        <h1 className="text-lg font-bold text-slate-900">Business Settings</h1>
        <p className="mt-2 text-sm text-rose-700">Settings could not be loaded. Check your connection and try again.</p>
        <Button className="mt-4" variant="outline" onClick={() => void refetch()}>Retry</Button>
      </div>
    );
  }

  return (
    <div className="space-y-5 pb-8">
      <div className="flex flex-col gap-3 rounded-2xl border border-emerald-100 bg-gradient-to-r from-white via-emerald-50/70 to-white p-5 shadow-sm sm:flex-row sm:items-center sm:justify-between">
        <div className="flex items-start gap-3">
          <div className="rounded-xl bg-emerald-100 p-3 text-emerald-800"><Store className="h-6 w-6" /></div>
          <div>
            <p className="text-[11px] font-bold uppercase tracking-widest text-emerald-800">Business account</p>
            <h1 className="text-2xl font-bold tracking-tight text-slate-900">Settings</h1>
            <p className="mt-1 max-w-2xl text-sm text-slate-600">Manage procurement notifications, communication channels and your workspace preferences.</p>
          </div>
        </div>
        <div className="flex shrink-0 gap-2">
          <Button type="button" variant="outline" onClick={resetSettings} disabled={saving}>Reset</Button>
          <Button type="button" onClick={saveSettings} disabled={saving} className="bg-emerald-700 text-white hover:bg-emerald-800">
            <Save className="mr-2 h-4 w-4" />{saving ? "Saving..." : "Save Settings"}
          </Button>
        </div>
      </div>

      <div className="grid gap-5 xl:grid-cols-[minmax(0,1.4fr)_minmax(300px,.8fr)]">
        <div className="space-y-5">
          <Card className="overflow-hidden rounded-2xl border-slate-200 shadow-sm">
            <CardHeader className="border-b border-slate-100 bg-slate-50/70">
              <CardTitle className="flex items-center gap-2 text-base"><Bell className="h-5 w-5 text-emerald-700" />Business notifications</CardTitle>
              <CardDescription>Choose which procurement, order and payment events should notify your team.</CardDescription>
            </CardHeader>
            <CardContent className="divide-y divide-slate-100 px-5 py-1">
              {notificationOptions.map(({ key, label, description, icon: Icon }) => (
                <div key={key} className="flex items-center gap-3 py-4">
                  <div className="rounded-lg bg-emerald-50 p-2 text-emerald-700"><Icon className="h-5 w-5" /></div>
                  <div className="min-w-0 flex-1">
                    <p className="text-sm font-semibold text-slate-900">{label}</p>
                    <p className="mt-0.5 text-xs leading-5 text-slate-500">{description}</p>
                  </div>
                  <Toggle checked={Boolean(settings.notifications[key])} onChange={(value) => setNotification(key, value)} label={label} />
                </div>
              ))}
            </CardContent>
          </Card>

          <Card className="overflow-hidden rounded-2xl border-slate-200 shadow-sm">
            <CardHeader className="border-b border-slate-100 bg-slate-50/70">
              <CardTitle className="flex items-center gap-2 text-base"><MessageSquare className="h-5 w-5 text-emerald-700" />Communication channels</CardTitle>
              <CardDescription>Choose the channels through which business account notifications are delivered.</CardDescription>
            </CardHeader>
            <CardContent className="divide-y divide-slate-100 px-5 py-1">
              {[
                { key: "email", label: "Email notifications", detail: "Receive business updates by email.", icon: Mail },
                { key: "sms", label: "SMS notifications", detail: "Receive important order and delivery alerts by SMS.", icon: Smartphone },
                { key: "push", label: "Browser push notifications", detail: "Receive supported real-time browser notifications.", icon: Bell },
              ].map(({ key, label, detail, icon: Icon }) => (
                <div key={key} className="flex items-center gap-3 py-3.5">
                  <Icon className="h-5 w-5 text-emerald-700" />
                  <div className="min-w-0 flex-1"><p className="text-sm font-semibold text-slate-900">{label}</p><p className="text-xs text-slate-500">{detail}</p></div>
                  <Toggle checked={Boolean(settings.channels[key])} onChange={(value) => setChannel(key, value)} label={label} />
                </div>
              ))}
            </CardContent>
          </Card>
        </div>

        <div className="space-y-5">
          <Card className="overflow-hidden rounded-2xl border-slate-200 shadow-sm">
            <CardHeader className="border-b border-slate-100 bg-slate-50/70">
              <CardTitle className="flex items-center gap-2 text-base"><Globe className="h-5 w-5 text-emerald-700" />Workspace preferences</CardTitle>
              <CardDescription>Choose your preferred language and appearance.</CardDescription>
            </CardHeader>
            <CardContent className="space-y-4 p-5">
              <div>
                <p className="mb-2 text-sm font-semibold text-slate-900">Language</p>
                <div className="grid grid-cols-3 gap-2">
                  {[
                    { value: "en", label: "English" },
                    { value: "ta", label: "தமிழ்" },
                    { value: "hi", label: "हिन्दी" },
                  ].map((option) => (
                    <button key={option.value} type="button" onClick={() => setSettings((current) => ({ ...current, preferences: { ...current.preferences, language: option.value } }))} className={`rounded-lg border px-2 py-2 text-xs font-semibold transition ${settings.preferences.language === option.value ? "border-emerald-300 bg-emerald-50 text-emerald-800" : "border-slate-200 text-slate-700 hover:bg-slate-50"}`}>
                      {option.label}
                    </button>
                  ))}
                </div>
              </div>
              <div>
                <p className="mb-2 text-sm font-semibold text-slate-900">Appearance</p>
                <div className="grid grid-cols-3 gap-2">
                  {[
                    { value: "system", label: "System", icon: Monitor },
                    { value: "light", label: "Light", icon: Sun },
                    { value: "dark", label: "Dark", icon: Moon },
                  ].map(({ value, label, icon: Icon }) => (
                    <button key={value} type="button" onClick={() => setSettings((current) => ({ ...current, preferences: { ...current.preferences, theme: value } }))} className={`flex flex-col items-center gap-1 rounded-lg border px-2 py-2.5 text-xs font-semibold transition ${settings.preferences.theme === value ? "border-emerald-300 bg-emerald-50 text-emerald-800" : "border-slate-200 text-slate-700 hover:bg-slate-50"}`}>
                      <Icon className="h-4 w-4" />{label}
                    </button>
                  ))}
                </div>
              </div>
            </CardContent>
          </Card>

          <Card className="overflow-hidden rounded-2xl border-slate-200 shadow-sm">
            <CardHeader className="border-b border-slate-100 bg-slate-50/70">
              <CardTitle className="flex items-center gap-2 text-base"><Building2 className="h-5 w-5 text-emerald-700" />Business account</CardTitle>
              <CardDescription>Keep company details separate from workspace preferences.</CardDescription>
            </CardHeader>
            <CardContent className="space-y-1 p-4">
              <Link href="/business/profile" className="flex items-center gap-3 rounded-lg p-3 transition hover:bg-slate-50">
                <Store className="h-5 w-5 text-emerald-700" />
                <span className="min-w-0 flex-1"><span className="block text-sm font-semibold text-slate-900">Business Profile</span><span className="block text-xs text-slate-500">Edit business name, type, GST and contact details.</span></span>
                <ChevronRight className="h-4 w-4 text-slate-400" />
              </Link>
              <Link href="/business/payments" className="flex items-center gap-3 rounded-lg p-3 transition hover:bg-slate-50">
                <CreditCard className="h-5 w-5 text-emerald-700" />
                <span className="min-w-0 flex-1"><span className="block text-sm font-semibold text-slate-900">Payment Settings</span><span className="block text-xs text-slate-500">View payments, invoices and transaction details.</span></span>
                <ChevronRight className="h-4 w-4 text-slate-400" />
              </Link>
              <Link href="/business/suppliers" className="flex items-center gap-3 rounded-lg p-3 transition hover:bg-slate-50">
                <Users className="h-5 w-5 text-emerald-700" />
                <span className="min-w-0 flex-1"><span className="block text-sm font-semibold text-slate-900">My Suppliers</span><span className="block text-xs text-slate-500">Review your farmer and supplier relationships.</span></span>
                <ChevronRight className="h-4 w-4 text-slate-400" />
              </Link>
            </CardContent>
          </Card>
        </div>
      </div>
    </div>
  );
}
