"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useSession } from "next-auth/react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  User,
  Camera,
  Phone,
  Bike,
  ShieldCheck,
  CheckCircle2,
  Star,
  Package,
  Wallet,
  Clock,
  Truck,
  Pencil,
  Save,
  X,
  Loader2,
  RefreshCw,
  AlertCircle,
  ArrowUpRight,
  Building2,
  Landmark,
  UserPlus,
  Clock,
  Check,
} from "lucide-react";
import { api } from "../../../lib/api/client";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../../components/ui/card";
import { Badge } from "../../../components/ui/badge";
import { Button } from "../../../components/ui/button";
import { Input } from "../../../components/ui/input";
import toast from "react-hot-toast";

type PersonalForm = {
  firstName: string;
  lastName: string;
  phone: string;
};

function getResponseData(value: any) {
  return value?.data?.data || value?.data || value || {};
}

function formatCurrency(value: unknown) {
  const amount = Number(value || 0);
  return `₹${amount.toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
}

function formatDate(value: unknown) {
  if (!value) return "Not available";
  const date = new Date(String(value));
  if (Number.isNaN(date.getTime())) return "Not available";
  return date.toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" });
}

function DetailRow({ label, value }: { label: string; value: unknown }) {
  const display = String(value ?? "").trim();
  return (
    <div className="delivery-profile-detail-row flex min-w-0 items-start justify-between gap-4 border-b border-slate-100 py-3 last:border-b-0">
      <span className="shrink-0 text-sm text-slate-500">{label}</span>
      <span className="min-w-0 break-words text-right text-sm font-semibold text-slate-800">{display || "Not provided"}</span>
    </div>
  );
}

function MetricCard({ label, value, note, icon: Icon }: {
  label: string;
  value: string;
  note?: string;
  icon: typeof Package;
}) {
  return (
    <Card className="delivery-profile-metric-card rounded-2xl border-slate-200 shadow-sm">
      <CardContent className="flex items-center gap-3 p-4">
        <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-emerald-50 text-emerald-700">
          <Icon className="h-5 w-5" />
        </div>
        <div className="min-w-0">
          <p className="text-xs text-slate-500">{label}</p>
          <p className="mt-0.5 truncate text-xl font-extrabold tabular-nums text-slate-900">{value}</p>
          {note ? <p className="mt-0.5 text-[11px] text-slate-500">{note}</p> : null}
        </div>
      </CardContent>
    </Card>
  );
}

export default function DeliveryProfilePage() {
  const { data: session, update: updateSession } = useSession();
  const avatarInputRef = useRef<HTMLInputElement>(null);
  const queryClient = useQueryClient();
  const accessToken = (session as any)?.accessToken as string | undefined;
  const sessionUser = (session?.user as any) || {};

  const [editing, setEditing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [uploadingAvatar, setUploadingAvatar] = useState(false);
  const [avatarFile, setAvatarFile] = useState<File | null>(null);
  const [avatarPreview, setAvatarPreview] = useState<string | null>(null);
  const [form, setForm] = useState<PersonalForm>({ firstName: "", lastName: "", phone: "" });
  const [selectedFacilityId, setSelectedFacilityId] = useState("");
  const [selectedFacilityType, setSelectedFacilityType] = useState("warehouse");

  const partnerQuery = useQuery({
    queryKey: ["deliveryProfile"],
    queryFn: () => api.get("/delivery/me"),
    enabled: Boolean(accessToken),
    retry: 1,
  });
  const profileQuery = useQuery({
    queryKey: ["deliveryProfileDetail"],
    queryFn: () => api.get("/delivery/me/profile"),
    enabled: Boolean(accessToken),
    retry: 1,
  });
  const accountQuery = useQuery({
    queryKey: ["myProfile"],
    queryFn: () => api.get("/users/me"),
    enabled: Boolean(accessToken),
    retry: 1,
  });
  const statsQuery = useQuery({
    queryKey: ["deliveryStats"],
    queryFn: () => api.get("/delivery/me/stats"),
    enabled: Boolean(accessToken),
    retry: 1,
  });
  const earningsQuery = useQuery({
    queryKey: ["deliveryEarnings"],
    queryFn: () => api.get("/delivery/me/earnings"),
    enabled: Boolean(accessToken),
    retry: 1,
  });
  const facilityDirectoryQuery = useQuery({
    queryKey: ["deliveryFacilityDirectory"],
    queryFn: () => api.get("/delivery/me/facility-directory"),
    enabled: Boolean(accessToken),
    retry: 1,
  });
  const facilityMembershipsQuery = useQuery({
    queryKey: ["deliveryFacilityMemberships"],
    queryFn: () => api.get("/delivery/me/facility-partners"),
    enabled: Boolean(accessToken),
    retry: 1,
  });
  const applyFacilityMutation = useMutation({
    mutationFn: () => api.post("/delivery/me/facility-partners/apply", {
      facilityId: selectedFacilityId,
      facilityType: selectedFacilityType,
    }),
    onSuccess: (response: any) => {
      const data = getResponseData(response);
      toast.success(data.message || "Facility application submitted");
      setSelectedFacilityId("");
      queryClient.invalidateQueries({ queryKey: ["deliveryFacilityMemberships"] });
    },
    onError: (error: any) => toast.error(error?.response?.data?.detail || error?.message || "Could not apply to facility"),
  });

  const partner = getResponseData(partnerQuery.data);
  const profile = getResponseData(profileQuery.data);
  const account = accountQuery.data?.user || accountQuery.data?.data?.user || {};
  const stats = getResponseData(statsQuery.data);
  const earnings = getResponseData(earningsQuery.data);
  const facilityDirectory = getResponseData(facilityDirectoryQuery.data).facilities || [];
  const facilityMembershipData = getResponseData(facilityMembershipsQuery.data);
  const facilityMemberships = facilityMembershipData.memberships || [];
  const activeFacilityOwner = facilityMembershipData.activeOwner || facilityMemberships.find((row: any) => row.status === "approved");
  const facilityOptions = facilityDirectory.filter((facility: any) => facility.facilityType === selectedFacilityType);
  const alreadyAppliedFacilityIds = new Set(facilityMemberships.filter((row: any) => ["pending", "approved"].includes(String(row.status))).map((row: any) => row.facilityId));
  const availableFacilities = facilityOptions.filter((facility: any) => !alreadyAppliedFacilityIds.has(facility.id));

  const displayName = useMemo(() => {
    const fromAccount = [account.first_name || account.firstName, account.last_name || account.lastName].filter(Boolean).join(" ").trim();
    return fromAccount || profile.name || partner.name || sessionUser.name || "Delivery Partner";
  }, [account, profile.name, partner.name, sessionUser.name]);

  const email = account.email || profile.email || partner.email || sessionUser.email || "";
  const phone = account.phone || profile.phone || partner.phone || "";
  const avatarUrl = account.avatar_url || account.avatarUrl || sessionUser.image || "";
  const isAvailable = Boolean(profile.isAvailable ?? partner.isAvailable);
  const licence = profile.drivingLicense || partner.drivingLicense || {};
  const licenceStatus = String(licence.status || profile.verificationStatus || partner.verificationStatus || "not_submitted").toLowerCase();
  const licenceStatusLabel =
    licenceStatus === "verified" ? "Verified" :
    licenceStatus === "submitted" ? "Under review" :
    licenceStatus === "rejected" ? "Rejected" : "Not submitted";
  const licenceVariant =
    licenceStatus === "verified" ? "success" :
    licenceStatus === "submitted" ? "warning" :
    licenceStatus === "rejected" ? "destructive" : "secondary";

  const vehicle = {
    type: partner.vehicleType || profile.vehicle?.type || "Not provided",
    number: partner.vehicleNumber || profile.vehicle?.registrationNo || "",
    model: partner.vehicleModel || profile.vehicle?.model || "",
    year: partner.vehicleYear || "",
    capacity: partner.capacity || "",
    fuel: partner.fuelType || "",
  };

  const totalDeliveries = Number(stats.totalDeliveries ?? stats.completedDeliveries ?? profile.totalDeliveries ?? partner.totalDeliveries ?? 0);
  const totalEarnings = Number(earnings.totalEarnings ?? stats.totalEarnings ?? profile.totalEarnings ?? partner.totalEarnings ?? 0);
  const averageRating = Number(stats.averageRating ?? profile.rating ?? partner.rating ?? 0);
  const onTimeRate = Number(stats.onTimeDelivery ?? profile.onTimeDelivery ?? partner.onTimeDelivery ?? 0);
  const partnerDisplayId = String(profile.displayId || partner.displayId || "").trim();
  const joinedDate = partner.joinedDate || partner.createdAt || partner.created_at || "";

  useEffect(() => {
    const firstName = account.first_name || account.firstName || "";
    const lastName = account.last_name || account.lastName || "";
    if (firstName || lastName || phone) {
      setForm({ firstName, lastName, phone: String(phone || "") });
    } else if (profile.name || partner.name) {
      const parts = String(profile.name || partner.name).trim().split(/\s+/);
      setForm({ firstName: parts.shift() || "", lastName: parts.join(" "), phone: String(phone || "") });
    }
  }, [account.first_name, account.firstName, account.last_name, account.lastName, phone, profile.name, partner.name]);

  useEffect(() => {
    if (avatarPreview) return;
    const savedAvatar = account.avatar_url || account.avatarUrl || sessionUser.image || "";
    if (savedAvatar && savedAvatar !== avatarUrl) setAvatarUrl(savedAvatar);
  }, [account.avatar_url, account.avatarUrl, sessionUser.image]);

  const refreshProfile = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["myProfile"] }),
      queryClient.invalidateQueries({ queryKey: ["deliveryProfile"] }),
      queryClient.invalidateQueries({ queryKey: ["deliveryProfileDetail"] }),
      queryClient.invalidateQueries({ queryKey: ["deliveryStats"] }),
      queryClient.invalidateQueries({ queryKey: ["deliveryEarnings"] }),
    ]);
  };

  const handleAvatarSelect = (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;
    if (!["image/jpeg", "image/png", "image/webp"].includes(file.type)) {
      toast.error("Choose a JPG, PNG or WebP image.");
      event.target.value = "";
      return;
    }
    if (file.size > 5 * 1024 * 1024) {
      toast.error("Profile photo must be under 5 MB.");
      event.target.value = "";
      return;
    }
    setAvatarFile(file);
    const reader = new FileReader();
    reader.onload = () => setAvatarPreview(String(reader.result || ""));
    reader.readAsDataURL(file);
  };

  const uploadAvatar = async (): Promise<string> => {
    if (!avatarFile) return avatarUrl;
    setUploadingAvatar(true);
    try {
      const body = new FormData();
      body.append("avatar", avatarFile);
      const response = await fetch("/api/upload/avatar", { method: "POST", body });
      const json = await response.json();
      if (!response.ok || !json?.data?.avatarUrl) {
        throw new Error(json?.error || "Profile photo upload failed.");
      }
      return String(json.data.avatarUrl);
    } finally {
      setUploadingAvatar(false);
    }
  };

  const cancelEdit = () => {
    setForm({
      firstName: account.first_name || account.firstName || displayName.split(/\s+/)[0] || "",
      lastName: account.last_name || account.lastName || displayName.split(/\s+/).slice(1).join(" "),
      phone: String(phone || ""),
    });
    setAvatarFile(null);
    setAvatarPreview(null);
    if (avatarInputRef.current) avatarInputRef.current.value = "";
    setEditing(false);
  };

  const savePersonalDetails = async () => {
    if (!form.firstName.trim() || !form.lastName.trim()) {
      toast.error("Enter your first and last name.");
      return;
    }
    if (!form.phone.trim()) {
      toast.error("Enter your contact phone number.");
      return;
    }
    setSaving(true);
    try {
      const newAvatarUrl = avatarFile ? await uploadAvatar() : "";
      await api.put("/users/me", {
        first_name: form.firstName.trim(),
        last_name: form.lastName.trim(),
        phone: form.phone.trim(),
        ...(newAvatarUrl ? { avatar_url: newAvatarUrl } : {}),
      });
      await refreshProfile();
      const refreshedAccount = await accountQuery.refetch();
      const savedUser = refreshedAccount.data?.user || refreshedAccount.data?.data?.user || {};
      const savedAvatar = savedUser.avatar_url || savedUser.avatarUrl || newAvatarUrl || avatarUrl;
      if (newAvatarUrl && savedAvatar !== newAvatarUrl) {
        throw new Error("Your details were saved, but the new profile photo could not be confirmed. Please refresh and check again.");
      }
      if (savedAvatar) {
        setAvatarUrl(String(savedAvatar));
        window.dispatchEvent(new CustomEvent("avatar-updated", { detail: String(savedAvatar) }));
      }
      setAvatarFile(null);
      setAvatarPreview(null);
      if (avatarInputRef.current) avatarInputRef.current.value = "";
      try {
        await updateSession({
          name: [form.firstName.trim(), form.lastName.trim()].filter(Boolean).join(" "),
          image: savedAvatar || avatarUrl,
          phone: form.phone.trim(),
        });
      } catch (sessionError) {
        console.warn("Delivery profile saved, but the shared session refresh failed:", sessionError);
      }
      setEditing(false);
      toast.success("Profile information updated.");
    } catch (error: any) {
      toast.error(error?.responseData?.detail || error?.message || "Unable to update profile.");
    } finally {
      setSaving(false);
    }
  };

  const isLoading = partnerQuery.isLoading || profileQuery.isLoading || accountQuery.isLoading;
  const isError = (partnerQuery.isError && profileQuery.isError && accountQuery.isError);

  const backendOrigin = (() => {
    try {
      return new URL(process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000/api/v1").origin;
    } catch {
      return "http://localhost:8000";
    }
  })();
  const licencePhoto = licence.photoUrl ? `${backendOrigin}${licence.photoUrl}` : "";

  if (isLoading) {
    return (
      <div className="delivery-profile-page space-y-5">
        <div className="h-32 animate-pulse rounded-2xl bg-muted" />
        <div className="grid gap-4 lg:grid-cols-3"><div className="h-28 animate-pulse rounded-xl bg-muted" /><div className="h-28 animate-pulse rounded-xl bg-muted" /><div className="h-28 animate-pulse rounded-xl bg-muted" /></div>
        <div className="h-72 animate-pulse rounded-2xl bg-muted" />
      </div>
    );
  }

  if (isError) {
    return (
      <div className="delivery-profile-page space-y-4">
        <Card className="rounded-2xl border-amber-200 bg-amber-50">
          <CardContent className="flex items-start gap-3 p-5">
            <AlertCircle className="mt-0.5 h-5 w-5 shrink-0 text-amber-700" />
            <div className="min-w-0 flex-1">
              <h1 className="text-lg font-bold text-amber-900">Unable to load your delivery profile</h1>
              <p className="mt-1 text-sm text-amber-800">Your account has not been changed. Check your connection and try again.</p>
              <Button size="sm" variant="outline" className="mt-3" onClick={() => { partnerQuery.refetch(); profileQuery.refetch(); accountQuery.refetch(); }}>
                <RefreshCw className="mr-2 h-4 w-4" />Try again
              </Button>
            </div>
          </CardContent>
        </Card>
      </div>
    );
  }

  return (
    <div className="delivery-profile-page space-y-5 pb-8">
      <header className="delivery-profile-hero relative isolate overflow-hidden rounded-2xl border border-emerald-200 bg-gradient-to-r from-emerald-700 via-emerald-800 to-teal-900 px-5 py-6 text-white shadow-sm sm:px-7">
        <div className="pointer-events-none absolute -right-10 -top-12 h-56 w-56 rounded-full border-[24px] border-white/10" />
        <div className="relative z-10 flex flex-wrap items-center gap-4">
          <div className="delivery-profile-avatar relative flex h-20 w-20 shrink-0 items-center justify-center overflow-hidden rounded-full border-2 border-white/40 bg-white/15 text-3xl font-extrabold text-white shadow">
            {(avatarPreview || avatarUrl) ? <img src={avatarPreview || avatarUrl} alt="Delivery partner profile" className="h-full w-full object-cover" /> : displayName.trim().charAt(0).toUpperCase()}
            {editing ? (
              <button type="button" aria-label="Change profile photo" onClick={() => avatarInputRef.current?.click()} className="absolute bottom-0 right-0 flex h-7 w-7 items-center justify-center rounded-full border border-white/70 bg-emerald-700 text-white shadow">
                <Camera className="h-3.5 w-3.5" />
              </button>
            ) : null}
            <input ref={avatarInputRef} type="file" accept="image/jpeg,image/png,image/webp" className="hidden" onChange={handleAvatarSelect} />
          </div>
          <div className="min-w-0 flex-1">
            <p className="text-[11px] font-bold uppercase tracking-[.16em] text-emerald-200">Delivery partner account</p>
            <h1 className="mt-1 text-2xl font-extrabold tracking-tight text-white">{displayName}</h1>
            <p className="mt-1 break-all text-sm text-emerald-50">{email || "Email not available"}</p>
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <Badge className={isAvailable ? "border-emerald-200 bg-emerald-100 text-emerald-900" : "border-slate-300 bg-slate-200 text-slate-800"}>
                {isAvailable ? "Available for deliveries" : "Currently offline"}
              </Badge>
              <Badge className="border-white/25 bg-white/10 text-white">Delivery Partner ID: {partnerDisplayId || "Not assigned"}</Badge>
            </div>
          </div>
          <Button asChild variant="secondary" className="shrink-0">
            <Link href="/delivery/settings"><Pencil className="mr-2 h-4 w-4" />Manage Settings</Link>
          </Button>
        </div>
      </header>

      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <MetricCard label="Total deliveries" value={totalDeliveries.toLocaleString("en-IN")} note="Completed deliveries" icon={Package} />
        <MetricCard label="Total earnings" value={formatCurrency(totalEarnings)} note="Recorded earnings" icon={Wallet} />
        <MetricCard label="Customer rating" value={averageRating.toFixed(1)} note="Average rating" icon={Star} />
        <MetricCard label="On-time delivery" value={`${onTimeRate.toFixed(1)}%`} note="Delivery performance" icon={Clock} />
      </div>

      <div className="grid items-start gap-5 xl:grid-cols-2">
        <Card className="delivery-profile-card overflow-hidden rounded-2xl border-slate-200 shadow-sm">
          <CardHeader className="delivery-profile-card-header border-b border-slate-100 bg-slate-50/70 px-5 py-4">
            <CardTitle className="flex items-center gap-2"><User className="h-5 w-5 text-emerald-700" />Personal Information</CardTitle>
            <CardDescription>Your registered name and contact information.</CardDescription>
          </CardHeader>
          <CardContent className="space-y-4 p-5">
            <div className="grid gap-4 sm:grid-cols-2">
              <div>
                <label className="mb-1.5 block text-sm font-semibold text-slate-700">First name</label>
                <Input disabled={!editing || saving} value={form.firstName} onChange={(event) => setForm((current) => ({ ...current, firstName: event.target.value }))} className="h-10 rounded-lg" />
              </div>
              <div>
                <label className="mb-1.5 block text-sm font-semibold text-slate-700">Last name</label>
                <Input disabled={!editing || saving} value={form.lastName} onChange={(event) => setForm((current) => ({ ...current, lastName: event.target.value }))} className="h-10 rounded-lg" />
              </div>
              <div>
                <label className="mb-1.5 block text-sm font-semibold text-slate-700">Email address</label>
                <Input disabled value={email} className="h-10 rounded-lg" />
                <p className="mt-1 text-[11px] text-slate-500">Login email is managed by your account.</p>
              </div>
              <div>
                <label className="mb-1.5 block text-sm font-semibold text-slate-700">Phone number</label>
                <Input disabled={!editing || saving} type="tel" value={form.phone} onChange={(event) => setForm((current) => ({ ...current, phone: event.target.value }))} className="h-10 rounded-lg" />
              </div>
            </div>
            <div className="flex flex-wrap justify-end gap-2 border-t border-slate-100 pt-4">
              {!editing ? (
                <Button type="button" variant="outline" onClick={() => setEditing(true)}><Pencil className="mr-2 h-4 w-4" />Edit Profile</Button>
              ) : (
                <>
                  <Button type="button" variant="outline" onClick={cancelEdit} disabled={saving}><X className="mr-2 h-4 w-4" />Cancel</Button>
                  <Button type="button" onClick={savePersonalDetails} disabled={saving || uploadingAvatar}>
                    {saving ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Save className="mr-2 h-4 w-4" />}
                    {saving ? (uploadingAvatar ? "Uploading photo..." : "Saving...") : "Save Profile"}
                  </Button>
                </>
              )}
            </div>
          </CardContent>
        </Card>

        <Card className="delivery-profile-card overflow-hidden rounded-2xl border-slate-200 shadow-sm">
          <CardHeader className="delivery-profile-card-header border-b border-slate-100 bg-slate-50/70 px-5 py-4">
            <CardTitle className="flex items-center gap-2"><Bike className="h-5 w-5 text-emerald-700" />Vehicle & Delivery Details</CardTitle>
            <CardDescription>Vehicle data used for delivery assignment and capacity matching.</CardDescription>
          </CardHeader>
          <CardContent className="space-y-3 p-5">
            <DetailRow label="Vehicle type" value={vehicle.type} />
            <DetailRow label="Registration number" value={vehicle.number} />
            <DetailRow label="Vehicle model" value={vehicle.model} />
            <DetailRow label="Manufacture year" value={vehicle.year} />
            <DetailRow label="Load capacity" value={vehicle.capacity ? `${vehicle.capacity} kg` : ""} />
            <DetailRow label="Fuel type" value={vehicle.fuel} />
            <div className="flex justify-end border-t border-slate-100 pt-3">
              <Button asChild variant="outline" size="sm"><Link href="/delivery/settings">Edit vehicle in Settings<ArrowUpRight className="ml-2 h-4 w-4" /></Link></Button>
            </div>
          </CardContent>
        </Card>

        <Card className="delivery-profile-card overflow-hidden rounded-2xl border-slate-200 shadow-sm">
          <CardHeader className="delivery-profile-card-header border-b border-slate-100 bg-slate-50/70 px-5 py-4">
            <CardTitle className="flex items-center gap-2"><ShieldCheck className="h-5 w-5 text-emerald-700" />Documents & Verification</CardTitle>
            <CardDescription>Your driving licence review and delivery verification status.</CardDescription>
          </CardHeader>
          <CardContent className="space-y-4 p-5">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <p className="text-sm font-semibold text-slate-800">Driving licence</p>
                <p className="mt-1 text-xs text-slate-500">{licenceStatus === "verified" ? "Verified by the AgriConnect team." : licenceStatus === "submitted" ? "Submitted and awaiting review." : licenceStatus === "rejected" ? "Rejected. Please review the admin remark." : "Not submitted yet."}</p>
              </div>
              <Badge variant={licenceVariant}>{licenceStatusLabel}</Badge>
            </div>
            {licenceNumberOrValue(licence.licenseNumber) ? <DetailRow label="Licence number" value={licence.licenseNumber} /> : null}
            {licence.expiryDate ? <DetailRow label="Expiry date" value={formatDate(licence.expiryDate)} /> : null}
            {licence.remark && licenceStatus === "rejected" ? <div className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-sm text-rose-800">Admin remark: {licence.remark}</div> : null}
            {licencePhoto ? <img src={licencePhoto} alt="Driving licence document" className="max-h-48 w-full rounded-xl border border-slate-200 object-contain" /> : null}
            <div className="flex justify-end border-t border-slate-100 pt-3">
              <Button asChild variant="outline" size="sm"><Link href="/delivery/settings">Manage documents in Settings<ArrowUpRight className="ml-2 h-4 w-4" /></Link></Button>
            </div>
          </CardContent>
        </Card>

        <Card className="delivery-profile-card overflow-hidden rounded-2xl border-slate-200 shadow-sm">
          <CardHeader className="delivery-profile-card-header border-b border-slate-100 bg-slate-50/70 px-5 py-4">
            <CardTitle className="flex items-center gap-2"><CheckCircle2 className="h-5 w-5 text-emerald-700" />Account & Availability</CardTitle>
            <CardDescription>Account verification and current delivery availability.</CardDescription>
          </CardHeader>
          <CardContent className="space-y-3 p-5">
            <DetailRow label="Partner status" value={isAvailable ? "Available" : "Offline"} />
            <DetailRow label="Identity verification" value={profile.isVerified || partner.isVerified ? "Verified" : "Pending"} />
            <DetailRow label="Member since" value={formatDate(joinedDate)} />
            <div className="flex justify-end border-t border-slate-100 pt-3">
              <Button asChild variant="outline" size="sm"><Link href="/delivery/settings">Manage availability & security<ArrowUpRight className="ml-2 h-4 w-4" /></Link></Button>
            </div>
          </CardContent>
        </Card>
      </div>

      <Card className="delivery-profile-card overflow-hidden rounded-2xl border-slate-200 shadow-sm">
        <CardHeader className="delivery-profile-card-header border-b border-slate-100 bg-slate-50/70 px-5 py-4">
          <CardTitle className="flex items-center gap-2"><Building2 className="h-5 w-5 text-emerald-700"/>Facility Membership</CardTitle>
          <CardDescription>Apply to work with one warehouse or Local Hub. A facility manager must approve your application before you receive facility-assigned final-mile deliveries.</CardDescription>
        </CardHeader>
        <CardContent className="space-y-4 p-5">
          {activeFacilityOwner ? (
            <div className="rounded-xl border border-emerald-200 bg-emerald-50/60 p-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div><p className="text-xs font-semibold uppercase tracking-wide text-emerald-800">Current facility owner</p><p className="mt-1 font-semibold text-slate-900">{activeFacilityOwner.facilityName}</p><p className="text-xs text-muted-foreground">{activeFacilityOwner.facilityType === "local_hub" ? "Local Hub" : "Main Warehouse"}</p></div>
                <Badge variant="success"><Check className="mr-1 h-3.5 w-3.5"/>Approved member</Badge>
              </div>
              <p className="mt-2 text-xs text-muted-foreground">Only this facility can directly assign final-mile customer deliveries to your partner account. To join another facility, ask the current owner to transfer your membership.</p>
            </div>
          ) : (
            <div className="rounded-xl border border-amber-200 bg-amber-50/60 p-4 text-sm text-amber-900">You do not currently have an approved facility membership. Apply to an active warehouse or Local Hub below.</div>
          )}

          <div className="grid gap-3 sm:grid-cols-3 sm:items-end">
            <div><label className="mb-1 block text-sm font-medium">Facility type</label><select className="h-10 w-full rounded-md border bg-background px-3 text-sm" value={selectedFacilityType} onChange={(event) => { setSelectedFacilityType(event.target.value); setSelectedFacilityId(""); }} disabled={Boolean(activeFacilityOwner)}><option value="warehouse">Main Warehouse</option><option value="local_hub">Local Hub</option></select></div>
            <div><label className="mb-1 block text-sm font-medium">Facility</label><select className="h-10 w-full rounded-md border bg-background px-3 text-sm" value={selectedFacilityId} onChange={(event) => setSelectedFacilityId(event.target.value)} disabled={Boolean(activeFacilityOwner) || facilityDirectoryQuery.isLoading}><option value="">Select a facility</option>{availableFacilities.map((facility: any) => <option key={facility.id} value={facility.id}>{facility.name}{facility.district ? " · " + facility.district : ""}</option>)}</select></div>
            <Button disabled={Boolean(activeFacilityOwner) || !selectedFacilityId || applyFacilityMutation.isPending || !profile.isVerified && !partner.isVerified} onClick={() => applyFacilityMutation.mutate()}><UserPlus className="mr-2 h-4 w-4"/>{applyFacilityMutation.isPending ? "Submitting…" : "Apply to facility"}</Button>
          </div>
          {(!profile.isVerified && !partner.isVerified) && <p className="text-xs text-amber-700">Complete identity verification before applying. Facilities can approve only verified delivery partners.</p>}
          {facilityDirectoryQuery.isError && <p className="text-xs text-rose-700">Could not load active facilities. Refresh your profile and try again.</p>}
          {!activeFacilityOwner && availableFacilities.length === 0 && !facilityDirectoryQuery.isLoading && <p className="text-xs text-muted-foreground">No additional active {selectedFacilityType === "local_hub" ? "Local Hubs" : "warehouses"} are available to apply to.</p>}

          <div className="space-y-2 border-t border-slate-100 pt-4">
            <div className="flex items-center justify-between gap-3"><p className="text-sm font-semibold">Applications and membership history</p><Button size="sm" variant="outline" onClick={() => { facilityDirectoryQuery.refetch(); facilityMembershipsQuery.refetch(); }} disabled={facilityMembershipsQuery.isFetching}><RefreshCw className="mr-1.5 h-3.5 w-3.5"/>Refresh</Button></div>
            {facilityMembershipsQuery.isLoading ? <p className="py-4 text-sm text-muted-foreground">Loading facility membership…</p> : facilityMembershipsQuery.isError ? <p className="py-4 text-sm text-rose-700">Could not load your facility application history.</p> : facilityMemberships.length === 0 ? <p className="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">No facility applications yet.</p> : <div className="divide-y rounded-lg border">{facilityMemberships.map((membership: any) => <div key={membership.id} className="flex flex-wrap items-center justify-between gap-3 p-3"><div><p className="text-sm font-semibold">{membership.facilityName}</p><p className="text-xs text-muted-foreground">{membership.facilityType === "local_hub" ? "Local Hub" : "Main Warehouse"} · Applied {membership.createdAt ? new Date(membership.createdAt).toLocaleDateString("en-IN") : "date unavailable"}</p>{membership.transferredAt && <p className="text-xs text-muted-foreground">Ownership transferred {new Date(membership.transferredAt).toLocaleDateString("en-IN")}</p>}</div><Badge variant={membership.status === "approved" ? "success" : membership.status === "pending" ? "warning" : membership.status === "rejected" ? "destructive" : "secondary"}>{String(membership.status || "unknown").replace(/_/g, " ")}</Badge></div>)}</div>}
          </div>
        </CardContent>
      </Card>

      <Card className="delivery-profile-quick-actions rounded-2xl border-slate-200 shadow-sm">
        <CardHeader className="delivery-profile-card-header border-b border-slate-100 bg-slate-50/70 px-5 py-4">
          <CardTitle className="flex items-center gap-2"><Truck className="h-5 w-5 text-emerald-700" />Quick Actions</CardTitle>
          <CardDescription>Navigate to your delivery workspace.</CardDescription>
        </CardHeader>
        <CardContent className="grid gap-2 p-4 sm:grid-cols-2 lg:grid-cols-4">
          {[
            { href: "/delivery/dashboard", label: "Dashboard", icon: Package },
            { href: "/delivery/deliveries", label: "My Deliveries", icon: Truck },
            { href: "/delivery/earnings", label: "Earnings", icon: Wallet },
            { href: "/delivery/settings", label: "Settings", icon: ShieldCheck },
          ].map(({ href, label, icon: Icon }) => (
            <Link key={href} href={href} className="delivery-profile-action flex items-center gap-3 rounded-xl border border-slate-200 p-3 text-sm font-semibold text-slate-700 transition hover:border-emerald-300 hover:bg-emerald-50">
              <Icon className="h-4 w-4 text-emerald-700" />
              <span className="flex-1">{label}</span>
              <ArrowUpRight className="h-4 w-4 text-slate-400" />
            </Link>
          ))}
        </CardContent>
      </Card>
    </div>
  );
}

function licenceNumberOrValue(value: unknown) {
  return Boolean(String(value ?? "").trim());
}
