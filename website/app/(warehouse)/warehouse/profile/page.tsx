"use client";

import { useEffect, useMemo, useState } from "react";
import { useSession } from "next-auth/react";
import Link from "next/link";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Warehouse,
  Building2,
  Package,
  ShieldCheck,
  Pencil,
  Save,
  X,
  Loader2,
  RefreshCw,
  UserRound,
  MapPinned,
  Boxes,
  CheckCircle2,
  AlertCircle,
} from "lucide-react";
import { WarehousePageHeader } from "../../../components/warehouse/warehouse-page-header";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../../components/ui/card";
import { Button } from "../../../components/ui/button";
import { Input } from "../../../components/ui/input";
import { Badge } from "../../../components/ui/badge";
import { Progress } from "../../../components/ui/progress";
import { api } from "../../../lib/api/client";
import toast from "react-hot-toast";

type WarehouseProfileForm = {
  name: string;
  addressLine1: string;
  addressLine2: string;
  city: string;
  state: string;
  postalCode: string;
  country: string;
  latitude: string;
  longitude: string;
  totalCapacity: string;
  coldStorageCapacity: string;
  serviceAreas: string;
  farmCollectionDistricts: string;
  supportedStorageTypes: string;
};

const EMPTY_FORM: WarehouseProfileForm = {
  name: "",
  addressLine1: "",
  addressLine2: "",
  city: "",
  state: "",
  postalCode: "",
  country: "India",
  latitude: "",
  longitude: "",
  totalCapacity: "",
  coldStorageCapacity: "",
  serviceAreas: "",
  farmCollectionDistricts: "",
  supportedStorageTypes: "",
};

function toWarehouseForm(value: any): WarehouseProfileForm {
  const warehouse = value || {};
  const coordinates = warehouse.location?.coordinates;
  const latitude = Array.isArray(coordinates) && coordinates.length > 1
    ? coordinates[1]
    : warehouse.location?.latitude ?? warehouse.location?.lat;
  const longitude = Array.isArray(coordinates) && coordinates.length > 0
    ? coordinates[0]
    : warehouse.location?.longitude ?? warehouse.location?.lng ?? warehouse.location?.lon;

  return {
    name: String(warehouse.name || warehouse.warehouseName || ""),
    addressLine1: String(warehouse.address?.line1 || warehouse.address?.street || ""),
    addressLine2: String(warehouse.address?.line2 || ""),
    city: String(warehouse.address?.city || ""),
    state: String(warehouse.address?.state || ""),
    postalCode: String(warehouse.address?.postalCode || warehouse.address?.pincode || ""),
    country: String(warehouse.address?.country || "India"),
    latitude: latitude !== null && latitude !== undefined ? String(latitude) : "",
    longitude: longitude !== null && longitude !== undefined ? String(longitude) : "",
    totalCapacity: String(warehouse.totalCapacity ?? ""),
    coldStorageCapacity: String(warehouse.coldStorageCapacity ?? ""),
    serviceAreas: Array.isArray(warehouse.serviceAreas) ? warehouse.serviceAreas.join(", ") : "",
    farmCollectionDistricts: Array.isArray(warehouse.farmCollectionDistricts) ? warehouse.farmCollectionDistricts.join(", ") : "",
    supportedStorageTypes: Array.isArray(warehouse.supportedStorageTypes) ? warehouse.supportedStorageTypes.join(", ") : "",
  };
}

function displayValue(value: unknown) {
  const text = String(value ?? "").trim();
  return text || "Not provided";
}

function ProfileField({
  label,
  value,
  editing,
  onChange,
  type = "text",
  placeholder,
}: {
  label: string;
  value: string;
  editing: boolean;
  onChange?: (value: string) => void;
  type?: string;
  placeholder?: string;
}) {
  return (
    <div className="min-w-0">
      <label className="mb-1.5 block text-xs font-semibold text-slate-700">{label}</label>
      {editing ? (
        <Input
          type={type}
          value={value}
          onChange={(event) => onChange?.(event.target.value)}
          placeholder={placeholder}
          className="h-10 w-full rounded-lg border-slate-200 bg-white"
        />
      ) : (
        <div className="warehouse-profile-value">{displayValue(value)}</div>
      )}
    </div>
  );
}

export default function WarehouseProfilePage() {
  const { data: session } = useSession();
  const queryClient = useQueryClient();
  const [form, setForm] = useState<WarehouseProfileForm>(EMPTY_FORM);
  const [editing, setEditing] = useState(false);
  const [saving, setSaving] = useState(false);

  const profileQuery = useQuery({
    queryKey: ["warehouseProfile"],
    queryFn: () => api.get("/warehouse/me"),
    retry: 1,
  });

  const warehouse = profileQuery.data || {};
  const accountName = session?.user?.name || "Warehouse Manager";
  const accountEmail = session?.user?.email || "";
  const isActive = warehouse.isActive !== false;
  const isVerified = warehouse.isVerified === true || warehouse.isVerified === "true";
  const usedCapacity = Number(warehouse.usedCapacity || 0);
  const totalCapacity = Number(warehouse.totalCapacity || 0);
  const coldUsed = Number(warehouse.coldStorageUsed || 0);
  const coldCapacity = Number(warehouse.coldStorageCapacity || 0);
  const capacityPercent = totalCapacity > 0 ? Math.min(100, Math.max(0, (usedCapacity / totalCapacity) * 100)) : 0;
  const coldPercent = coldCapacity > 0 ? Math.min(100, Math.max(0, (coldUsed / coldCapacity) * 100)) : 0;

  useEffect(() => {
    if (profileQuery.data) setForm(toWarehouseForm(profileQuery.data));
  }, [profileQuery.data]);

  const memberSince = useMemo(() => {
    const createdAt = warehouse.createdAt;
    if (!createdAt) return "";
    const date = new Date(createdAt);
    return Number.isNaN(date.getTime()) ? "" : date.toLocaleDateString("en-IN", { month: "long", year: "numeric" });
  }, [warehouse.createdAt]);

  const updateField = (key: keyof WarehouseProfileForm, value: string) => {
    setForm((current) => ({ ...current, [key]: value }));
  };

  const handleCancel = () => {
    setForm(toWarehouseForm(warehouse));
    setEditing(false);
  };

  const handleSave = async () => {
    if (!form.name.trim()) {
      toast.error("Enter a warehouse name.");
      return;
    }

    const parsedTotal = Number(form.totalCapacity || 0);
    const parsedCold = Number(form.coldStorageCapacity || 0);
    if (!Number.isFinite(parsedTotal) || parsedTotal < 0 || !Number.isFinite(parsedCold) || parsedCold < 0) {
      toast.error("Capacity values must be zero or greater.");
      return;
    }

    setSaving(true);
    try {
      const latitude = Number(form.latitude || 0);
      const longitude = Number(form.longitude || 0);
      const payload = {
        name: form.name.trim(),
        address: {
          line1: form.addressLine1.trim(),
          line2: form.addressLine2.trim(),
          city: form.city.trim(),
          state: form.state.trim(),
          postalCode: form.postalCode.trim(),
          country: form.country.trim(),
        },
        location: {
          type: "Point",
          coordinates: [longitude, latitude],
          latitude,
          longitude,
        },
        totalCapacity: parsedTotal,
        coldStorageCapacity: parsedCold,
        serviceAreas: form.serviceAreas.split(",").map((value) => value.trim()).filter(Boolean),
        farmCollectionDistricts: form.farmCollectionDistricts.split(",").map((value) => value.trim()).filter(Boolean),
        supportedStorageTypes: form.supportedStorageTypes.split(",").map((value) => value.trim().toLowerCase()).filter(Boolean),
      };

      const response: any = await api.put("/warehouse/me", payload);
      if (response?.success === false) {
        throw new Error(response?.detail || response?.message || "Warehouse profile was not saved.");
      }

      await queryClient.invalidateQueries({ queryKey: ["warehouseProfile"] });
      await queryClient.invalidateQueries({ queryKey: ["warehouseSettings"] });
      const refreshed = await profileQuery.refetch();
      if (!refreshed.data) throw new Error("Profile saved, but the latest warehouse details could not be reloaded.");

      setForm(toWarehouseForm(refreshed.data));
      setEditing(false);
      toast.success("Warehouse profile saved successfully.");
    } catch (error: any) {
      toast.error(error?.responseData?.detail || error?.message || "Unable to save warehouse profile.");
    } finally {
      setSaving(false);
    }
  };

  if (profileQuery.isLoading) {
    return (
      <div className="warehouse-profile-page space-y-5">
        <div className="h-24 animate-pulse rounded-2xl bg-muted" />
        <div className="grid gap-5 lg:grid-cols-[minmax(0,1.6fr)_minmax(300px,.8fr)]">
          <div className="h-[520px] animate-pulse rounded-2xl bg-muted" />
          <div className="h-[360px] animate-pulse rounded-2xl bg-muted" />
        </div>
      </div>
    );
  }

  if (profileQuery.isError && !profileQuery.data) {
    return (
      <div className="warehouse-profile-page space-y-4">
        <Card className="rounded-2xl border-amber-200 bg-amber-50">
          <CardContent className="flex items-start gap-3 p-5">
            <AlertCircle className="mt-0.5 h-5 w-5 text-amber-700" />
            <div className="min-w-0 flex-1">
              <h1 className="text-lg font-bold text-amber-900">Unable to load warehouse profile</h1>
              <p className="mt-1 text-sm text-amber-800">Your warehouse information has not been changed. Check your connection and try again.</p>
              <Button size="sm" variant="outline" className="mt-3" onClick={() => profileQuery.refetch()}>
                <RefreshCw className="mr-2 h-4 w-4" />Try again
              </Button>
            </div>
          </CardContent>
        </Card>
      </div>
    );
  }

  return (
    <div className="warehouse-profile-page space-y-5 pb-8">
      <WarehousePageHeader
        eyebrow="Warehouse account"
        title="My Warehouse Profile"
        description="View and update your warehouse identity, location, capacity and service coverage."
        meta={memberSince ? <span>Member since {memberSince}</span> : <span>Warehouse account details</span>}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            {!editing ? (
              <Button size="sm" onClick={() => setEditing(true)}>
                <Pencil className="mr-2 h-4 w-4" />Edit Profile
              </Button>
            ) : (
              <>
                <Button size="sm" onClick={handleSave} disabled={saving}>
                  {saving ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Save className="mr-2 h-4 w-4" />}
                  {saving ? "Saving..." : "Save Profile"}
                </Button>
                <Button size="sm" variant="outline" onClick={handleCancel} disabled={saving}>
                  <X className="mr-2 h-4 w-4" />Cancel
                </Button>
              </>
            )}
          </div>
        }
      />

      <div className="grid items-start gap-5 xl:grid-cols-[minmax(0,1.65fr)_minmax(300px,.85fr)]">
        <div className="min-w-0 space-y-5">
          <Card className="warehouse-profile-details-card overflow-hidden rounded-2xl border-slate-200/90 shadow-sm">
            <CardHeader className="border-b border-slate-100 bg-slate-50/70 px-5 py-4">
              <CardTitle className="flex items-center gap-2"><Warehouse className="h-5 w-5 text-emerald-700" />Warehouse Details</CardTitle>
              <CardDescription>Core information used across warehouse operations.</CardDescription>
            </CardHeader>
            <CardContent className="grid gap-4 p-5 sm:grid-cols-2">
              <div className="sm:col-span-2">
                <ProfileField label="Warehouse Name *" value={form.name} editing={editing} onChange={(value) => updateField("name", value)} />
              </div>
              <ProfileField label="Address Line 1" value={form.addressLine1} editing={editing} onChange={(value) => updateField("addressLine1", value)} />
              <ProfileField label="Address Line 2" value={form.addressLine2} editing={editing} onChange={(value) => updateField("addressLine2", value)} />
              <ProfileField label="City" value={form.city} editing={editing} onChange={(value) => updateField("city", value)} />
              <ProfileField label="State" value={form.state} editing={editing} onChange={(value) => updateField("state", value)} />
              <ProfileField label="Postal Code" value={form.postalCode} editing={editing} onChange={(value) => updateField("postalCode", value)} />
              <ProfileField label="Country" value={form.country} editing={editing} onChange={(value) => updateField("country", value)} />
            </CardContent>
          </Card>

          <Card className="warehouse-profile-details-card overflow-hidden rounded-2xl border-slate-200/90 shadow-sm">
            <CardHeader className="border-b border-slate-100 bg-slate-50/70 px-5 py-4">
              <CardTitle className="flex items-center gap-2"><MapPinned className="h-5 w-5 text-emerald-700" />Location & Coverage</CardTitle>
              <CardDescription>Location, service areas and farm collection districts used for routing and pickup assignment.</CardDescription>
            </CardHeader>
            <CardContent className="grid gap-4 p-5 sm:grid-cols-2">
              <ProfileField label="Latitude" value={form.latitude} editing={editing} onChange={(value) => updateField("latitude", value)} />
              <ProfileField label="Longitude" value={form.longitude} editing={editing} onChange={(value) => updateField("longitude", value)} />
              <div className="sm:col-span-2">
                <ProfileField label="Service Areas (comma-separated)" value={form.serviceAreas} editing={editing} onChange={(value) => updateField("serviceAreas", value)} placeholder="Coimbatore, Tiruppur, Erode" />
              </div>
              <div className="sm:col-span-2">
                <ProfileField label="Farm Collection Districts (comma-separated)" value={form.farmCollectionDistricts} editing={editing} onChange={(value) => updateField("farmCollectionDistricts", value)} placeholder="Tiruchirappalli, Perambalur" />
              </div>
            </CardContent>
          </Card>

          <Card className="warehouse-profile-details-card overflow-hidden rounded-2xl border-slate-200/90 shadow-sm">
            <CardHeader className="border-b border-slate-100 bg-slate-50/70 px-5 py-4">
              <CardTitle className="flex items-center gap-2"><Boxes className="h-5 w-5 text-emerald-700" />Capacity & Storage</CardTitle>
              <CardDescription>Configured capacities and supported storage types. Used quantities are calculated from live inventory.</CardDescription>
            </CardHeader>
            <CardContent className="grid gap-4 p-5 sm:grid-cols-2">
              <ProfileField label="Total Capacity" value={form.totalCapacity} editing={editing} onChange={(value) => updateField("totalCapacity", value)} type="number" />
              <ProfileField label="Cold Storage Capacity" value={form.coldStorageCapacity} editing={editing} onChange={(value) => updateField("coldStorageCapacity", value)} type="number" />
              <div className="sm:col-span-2">
                <ProfileField label="Supported Storage Types (comma-separated)" value={form.supportedStorageTypes} editing={editing} onChange={(value) => updateField("supportedStorageTypes", value)} placeholder="ambient, chilled, frozen" />
              </div>
            </CardContent>
          </Card>
        </div>

        <aside className="space-y-5">
          <Card className="warehouse-profile-account-card overflow-hidden rounded-2xl border-slate-200/90 shadow-sm">
            <CardHeader className="border-b border-slate-100 bg-slate-50/70 px-5 py-4">
              <CardTitle className="flex items-center gap-2"><UserRound className="h-5 w-5 text-emerald-700" />Account</CardTitle>
              <CardDescription>Signed-in warehouse manager account.</CardDescription>
            </CardHeader>
            <CardContent className="space-y-4 p-5">
              <div className="flex items-center gap-3">
                <div className="flex h-12 w-12 items-center justify-center rounded-full bg-emerald-100 text-emerald-800"><UserRound className="h-6 w-6" /></div>
                <div className="min-w-0">
                  <p className="truncate text-sm font-semibold text-slate-900">{accountName}</p>
                  <p className="break-all text-xs text-slate-500">{accountEmail || "Account email not available"}</p>
                </div>
              </div>
              <div className="flex items-center justify-between gap-3">
                <span className="text-sm text-muted-foreground">Warehouse status</span>
                <Badge variant={isActive ? "success" : "secondary"}>{isActive ? "Active" : "Inactive"}</Badge>
              </div>
              <div className="flex items-center justify-between gap-3">
                <span className="text-sm text-muted-foreground">Verification</span>
                <Badge variant={isVerified ? "success" : "outline"}>{isVerified ? "Verified" : "Pending"}</Badge>
              </div>
              <div className="rounded-xl border border-emerald-200 bg-emerald-50/60 p-3">
                <div className="flex items-center gap-2 text-sm font-semibold text-emerald-800">
                  {isVerified ? <CheckCircle2 className="h-4 w-4" /> : <ShieldCheck className="h-4 w-4" />}
                  {isVerified ? "Verified warehouse" : "Verification pending"}
                </div>
                <p className="mt-1 text-xs leading-5 text-emerald-800">Activation and verification are managed by the warehouse approval process and cannot be edited here.</p>
              </div>
            </CardContent>
          </Card>

          <Card className="warehouse-profile-capacity-card overflow-hidden rounded-2xl border-slate-200/90 shadow-sm">
            <CardHeader className="border-b border-slate-100 bg-slate-50/70 px-5 py-4">
              <CardTitle className="flex items-center gap-2"><Package className="h-5 w-5 text-emerald-700" />Live Capacity</CardTitle>
              <CardDescription>Usage is calculated automatically from live inventory records.</CardDescription>
            </CardHeader>
            <CardContent className="space-y-5 p-5">
              <div className="space-y-2">
                <div className="flex items-center justify-between gap-3 text-sm">
                  <span className="font-medium text-slate-700">General capacity</span>
                  <span className="font-semibold tabular-nums text-slate-900">{totalCapacity > 0 ? `${Math.round(capacityPercent)}%` : "Not configured"}</span>
                </div>
                <Progress value={capacityPercent} className="h-2 bg-slate-100" />
                <p className="text-xs text-slate-500">{usedCapacity.toLocaleString()} used of {totalCapacity.toLocaleString()} total capacity</p>
              </div>
              <div className="space-y-2">
                <div className="flex items-center justify-between gap-3 text-sm">
                  <span className="font-medium text-slate-700">Cold storage</span>
                  <span className="font-semibold tabular-nums text-slate-900">{coldCapacity > 0 ? `${Math.round(coldPercent)}%` : "Not configured"}</span>
                </div>
                <Progress value={coldPercent} className="h-2 bg-slate-100" />
                <p className="text-xs text-slate-500">{coldUsed.toLocaleString()} used of {coldCapacity.toLocaleString()} total capacity</p>
              </div>
              <div className="rounded-xl border border-slate-200 bg-slate-50 p-3 text-xs text-muted-foreground">
                <p className="font-semibold text-slate-800">System calculated</p>
                <p className="mt-1 leading-5 text-slate-500">Used capacity is read-only and is never overwritten by profile edits.</p>
              </div>
            </CardContent>
          </Card>

          <Card className="warehouse-profile-quick-actions rounded-2xl border-slate-200/90 shadow-sm">
            <CardHeader className="pb-2"><CardTitle className="text-base">Quick Actions</CardTitle></CardHeader>
            <CardContent className="space-y-1 px-4 pb-4">
              {[
                { href: "/warehouse/dashboard", label: "Dashboard", icon: Building2 },
                { href: "/warehouse/settings", label: "Settings", icon: ShieldCheck },
                { href: "/warehouse/analytics", label: "Analytics", icon: Boxes },
              ].map(({ href, label, icon: Icon }) => (
                <Link key={href} href={href} className="flex items-center gap-3 rounded-lg px-2 py-2.5 text-sm font-semibold text-slate-700 transition hover:bg-emerald-50 hover:text-emerald-800">
                  <Icon className="h-4 w-4 text-emerald-700" /><span className="flex-1">{label}</span>
                </Link>
              ))}
            </CardContent>
          </Card>
        </aside>
      </div>
    </div>
  );
}
