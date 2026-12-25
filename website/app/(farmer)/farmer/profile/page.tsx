"use client";

import { useEffect, useMemo, useRef, useState, type ChangeEvent } from "react";
import Link from "next/link";
import { useSession } from "next-auth/react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  User,
  Camera,
  Loader2,
  Save,
  X,
  Pencil,
  Mail,
  Phone,
  MapPin,
  Store,
  ShieldCheck,
  Star,
  CalendarClock,
  Truck,
  Package,
  Wallet,
  LockKeyhole,
  ChevronRight,
  CircleAlert,
  CheckCircle2,
} from "lucide-react";
import { api } from "../../../lib/api/client";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../../components/ui/card";
import { Badge as StatusBadge } from "../../../components/ui/badge";
import { Button } from "../../../components/ui/button";
import { Input } from "../../../components/ui/input";
import toast from "react-hot-toast";

type FarmerProfileForm = {
  farmName: string;
  ownerName: string;
  phone: string;
  email: string;
  city: string;
  weeklyPickupWindow: string;
  farmAddress: string;
  farmVillage: string;
  farmTaluk: string;
  pickupInstructions: string;
  profileImage: string;
};

const EMPTY_PROFILE: FarmerProfileForm = {
  farmName: "",
  ownerName: "",
  phone: "",
  email: "",
  city: "",
  weeklyPickupWindow: "",
  farmAddress: "",
  farmVillage: "",
  farmTaluk: "",
  pickupInstructions: "",
  profileImage: "",
};

function toFarmerProfileForm(value: any): FarmerProfileForm {
  const p = value || {};
  return {
    farmName: String(p.farmName || ""),
    ownerName: String(p.ownerName || p.name || ""),
    phone: String(p.phone || ""),
    email: String(p.email || ""),
    city: String(p.city || ""),
    weeklyPickupWindow: String(p.weeklyPickupWindow || ""),
    farmAddress: String(p.farmAddress || p.address || ""),
    farmVillage: String(p.farmVillage || p.farmAreaName || p.village || ""),
    farmTaluk: String(p.farmTaluk || p.taluk || p.subDistrict || ""),
    pickupInstructions: String(p.pickupInstructions || ""),
    profileImage: String(p.profileImage || ""),
  };
}

function displayValue(value: unknown) {
  const text = String(value ?? "").trim();
  return text || "Not provided";
}

function DetailField({
  label,
  value,
  icon: Icon,
}: {
  label: string;
  value: string;
  icon?: typeof User;
}) {
  return (
    <div className="farmer-profile-detail-field min-w-0 rounded-xl border border-slate-200 bg-slate-50/80 px-3 py-3">
      <p className="mb-1.5 flex items-center gap-2 text-xs font-semibold text-slate-500">
        {Icon ? <Icon className="h-3.5 w-3.5 text-emerald-700" /> : null}
        {label}
      </p>
      <p className="break-words text-sm font-semibold text-slate-900">{displayValue(value)}</p>
    </div>
  );
}

export default function FarmerProfilePage() {
  const { data: session } = useSession();
  const queryClient = useQueryClient();
  const fileInputRef = useRef<HTMLInputElement>(null);
  const accessToken = (session as any)?.accessToken;
  const sessionUser = (session?.user as any) || {};

  const [form, setForm] = useState<FarmerProfileForm>(EMPTY_PROFILE);
  const [editing, setEditing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [uploading, setUploading] = useState(false);

  const profileQuery = useQuery({
    queryKey: ["farmerProfile"],
    queryFn: () => api.get("/farmers/me/profile"),
    enabled: Boolean(accessToken),
    retry: 1,
  });

  const accountQuery = useQuery({
    queryKey: ["myProfile"],
    queryFn: () => api.get("/users/me"),
    enabled: Boolean(accessToken),
    retry: 1,
  });

  const scoreQuery = useQuery({
    queryKey: ["farmerTrustScore"],
    queryFn: () => api.get("/kyc/verification-status"),
    enabled: Boolean(accessToken),
    retry: 1,
  });

  const profile = profileQuery.data?.data || {};
  const account = accountQuery.data?.user || sessionUser;

  useEffect(() => {
    const savedProfile = profileQuery.data?.data;
    if (!savedProfile) return;
    setForm({
      ...toFarmerProfileForm(savedProfile),
      ownerName: String(savedProfile.ownerName || savedProfile.name || account.name || sessionUser.name || "Farmer"),
      email: String(savedProfile.email || account.email || sessionUser.email || ""),
    });
  }, [profileQuery.data?.data, account.name, account.email, sessionUser.name, sessionUser.email]);

  const profilePhotoUrl = useMemo(() => {
    if (!form.profileImage) return "";
    if (form.profileImage.startsWith("/uploads/")) {
      const base = (process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000")
        .replace(/\/api\/v1\/?$/, "")
        .replace(/\/$/, "");
      return `${base}${form.profileImage}`;
    }
    return form.profileImage;
  }, [form.profileImage]);

  const displayName = form.ownerName || account.name || sessionUser.name || "Farmer";
  const farmName = form.farmName || "Farm name not set";
  const memberSinceRaw = profile.createdAt || profile.created_at || account.created_at || account.createdAt;
  const memberSince = memberSinceRaw
    ? new Date(memberSinceRaw).toLocaleDateString("en-IN", { month: "long", year: "numeric" })
    : "";
  const verificationValue = profile.isVerified ?? profile.is_verified;
  const isFarmVerified = verificationValue === true || verificationValue === "true";
  const isAccountActive = account.is_active !== false && account.isActive !== false;
  const isEmailVerified = account.is_verified === true || account.isVerified === true;
  const isPhoneVerified = account.phone_verified === true || account.is_phone_verified === true || account.phoneVerified === true;
  const scoreInfo = scoreQuery.data?.data || scoreQuery.data || {};
  const trustScore = Math.max(0, Math.min(100, Math.round(Number(scoreInfo.trustScore ?? 0))));
  const rating = Number(profile.rating || 0);
  const ratingCount = Number(profile.ratingCount || 0);
  const crops = Array.isArray(profile.crops)
    ? profile.crops
    : Array.isArray(profile.cropsGrown)
      ? profile.cropsGrown
      : [];
  const profileFields = [
    form.ownerName,
    form.phone,
    form.email,
    form.farmName,
    form.farmAddress,
    form.farmVillage,
    form.farmTaluk,
    form.city,
    form.weeklyPickupWindow,
  ];
  const completion = Math.round((profileFields.filter((item) => String(item || "").trim()).length / profileFields.length) * 100);

  const updateField = (key: keyof FarmerProfileForm, value: string) => {
    setForm((current) => ({ ...current, [key]: value }));
  };

  const handlePhotoSelect = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    if (!file.type.startsWith("image/")) {
      toast.error("Please select an image file.");
      return;
    }
    if (file.size > 5 * 1024 * 1024) {
      toast.error("Profile photo must be 5 MB or smaller.");
      return;
    }

    setUploading(true);
    try {
      const response: any = await api.upload("/kyc/upload", file);
      const imageUrl = response?.data?.url;
      if (!imageUrl) throw new Error("The upload did not return an image URL.");
      updateField("profileImage", imageUrl);
      toast.success("Photo uploaded. Save your profile to apply it.");
    } catch (error: any) {
      toast.error(error?.message || "Unable to upload your profile photo.");
    } finally {
      setUploading(false);
    }
  };

  const handleSave = async () => {
    if (!form.ownerName.trim()) {
      toast.error("Enter the farm owner's name.");
      return;
    }
    setSaving(true);
    try {
      const payload: FarmerProfileForm = {
        ...form,
        farmName: form.farmName.trim(),
        ownerName: form.ownerName.trim(),
        phone: form.phone.trim(),
        email: form.email.trim(),
        city: form.city.trim(),
        weeklyPickupWindow: form.weeklyPickupWindow.trim(),
        farmAddress: form.farmAddress.trim(),
        farmVillage: form.farmVillage.trim(),
        farmTaluk: form.farmTaluk.trim(),
        pickupInstructions: form.pickupInstructions.trim(),
      };
      const response: any = await api.put("/farmers/me/profile", payload);
      if (response?.success === false) {
        throw new Error(response?.detail || response?.message || "The farmer profile was not saved.");
      }
      await queryClient.invalidateQueries({ queryKey: ["farmerProfile"] });
      const refreshed = await profileQuery.refetch();
      if (!refreshed.data?.data) {
        throw new Error("Profile saved, but the latest farmer profile could not be reloaded.");
      }
      setForm(toFarmerProfileForm(refreshed.data.data));
      setEditing(false);
      toast.success("Farmer profile saved successfully.");
    } catch (error: any) {
      toast.error(error?.responseData?.detail || error?.message || "Unable to save farmer profile.");
    } finally {
      setSaving(false);
    }
  };

  const handleCancel = () => {
    setForm({
      ...toFarmerProfileForm(profile),
      ownerName: String(profile.ownerName || profile.name || account.name || sessionUser.name || "Farmer"),
      email: String(profile.email || account.email || sessionUser.email || ""),
    });
    setEditing(false);
  };

  const isLoading = profileQuery.isLoading || accountQuery.isLoading;
  const loadError = profileQuery.isError || accountQuery.isError;

  if (isLoading) {
    return (
      <div className="space-y-4">
        <div className="h-32 animate-pulse rounded-2xl bg-muted" />
        <div className="grid gap-4 xl:grid-cols-[minmax(0,1.8fr)_minmax(300px,.9fr)]">
          <div className="space-y-4">
            <div className="h-40 animate-pulse rounded-2xl bg-muted" />
            <div className="h-56 animate-pulse rounded-2xl bg-muted" />
          </div>
          <div className="h-80 animate-pulse rounded-2xl bg-muted" />
        </div>
      </div>
    );
  }

  if (loadError && !profileQuery.data?.data) {
    return (
      <div className="space-y-4">
        <Card className="rounded-2xl border-amber-200 bg-amber-50">
          <CardContent className="flex items-start gap-3 p-5">
            <CircleAlert className="mt-0.5 h-5 w-5 text-amber-700" />
            <div className="min-w-0 flex-1">
              <h1 className="text-lg font-bold text-amber-900">Unable to load farmer profile</h1>
              <p className="mt-1 text-sm text-amber-800">Check your connection and try again. Your saved farmer profile has not been changed.</p>
              <Button className="mt-3" size="sm" onClick={() => { void profileQuery.refetch(); void accountQuery.refetch(); }}>
                Try again
              </Button>
            </div>
          </CardContent>
        </Card>
      </div>
    );
  }

  return (
    <div className="farmer-profile-page space-y-4 px-1 py-1 sm:px-2">
      <header className="farmer-profile-header relative isolate overflow-hidden rounded-2xl border border-emerald-100 bg-gradient-to-r from-white via-emerald-50 to-sky-100 px-5 py-5 shadow-sm sm:px-7">
        <div aria-hidden="true" className="pointer-events-none absolute inset-y-0 right-0 w-[62%] overflow-hidden">
          <div className="absolute inset-0 bg-gradient-to-r from-white via-white/45 to-transparent" />
          <div className="absolute -bottom-12 right-[-5%] h-28 w-[110%] -rotate-3 rounded-[50%] bg-gradient-to-b from-lime-300 to-emerald-500 opacity-75" />
          <div className="absolute -bottom-14 right-[18%] h-32 w-[65%] -rotate-6 rounded-[50%] bg-gradient-to-b from-sky-200 via-emerald-200 to-green-500 opacity-80" />
        </div>
        <div className="relative z-10 flex flex-wrap items-center justify-between gap-4">
          <div className="flex items-center gap-4">
            <span className="flex h-14 w-14 items-center justify-center rounded-full bg-emerald-100 text-emerald-700 ring-4 ring-white/70">
              <User className="h-8 w-8" />
            </span>
            <div>
              <h1 className="text-2xl font-bold tracking-tight text-slate-950 sm:text-3xl">My Farmer Profile</h1>
              <p className="mt-1 text-sm font-medium text-slate-700">Manage your personal information, farm details and verification status.</p>
            </div>
          </div>
          <div className="flex flex-wrap gap-2">
            {!editing ? (
              <Button variant="outline" className="border-emerald-600 bg-white/90 text-emerald-800 hover:bg-emerald-50" onClick={() => setEditing(true)}>
                <Pencil className="mr-2 h-4 w-4" />Edit Profile
              </Button>
            ) : (
              <>
                <Button onClick={handleSave} disabled={saving || uploading}>
                  {saving ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Save className="mr-2 h-4 w-4" />}Save Profile
                </Button>
                <Button variant="outline" onClick={handleCancel}><X className="mr-2 h-4 w-4" />Cancel</Button>
              </>
            )}
          </div>
        </div>
      </header>

      <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1.8fr)_minmax(300px,.9fr)]">
        <div className="min-w-0 space-y-4">
          <Card className="farmer-profile-identity-card rounded-2xl border-slate-200 shadow-sm">
            <CardContent className="flex flex-col gap-4 p-4 sm:flex-row sm:items-center sm:px-6 sm:py-5">
              <div className="relative h-28 w-28 shrink-0 overflow-hidden rounded-2xl bg-gradient-to-br from-sky-100 to-emerald-50 ring-1 ring-slate-200">
                {profilePhotoUrl ? (
                  <img src={profilePhotoUrl} alt="Farmer profile" className="h-full w-full object-cover" />
                ) : (
                  <div className="flex h-full w-full items-center justify-center text-emerald-700"><Store className="h-14 w-14" /></div>
                )}
                {editing && (
                  <button type="button" onClick={() => fileInputRef.current?.click()} className="absolute bottom-1 right-1 flex h-9 w-9 items-center justify-center rounded-full bg-emerald-700 text-white shadow-md" aria-label="Change profile photo">
                    <Camera className="h-4 w-4" />
                  </button>
                )}
                <input ref={fileInputRef} type="file" accept="image/png,image/jpeg,image/webp" className="hidden" onChange={handlePhotoSelect} />
              </div>
              {editing ? (
                <div className="flex shrink-0 flex-col items-start gap-1 sm:w-32">
                  <p className="text-xs font-semibold text-slate-700">Profile Photo</p>
                  <Button type="button" size="sm" variant="outline" disabled={uploading} onClick={() => fileInputRef.current?.click()} className="h-9 rounded-lg border-emerald-300 px-3 text-xs font-semibold">
                    {uploading ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : <Camera className="mr-2 h-4 w-4" />}
                    {uploading ? "Uploading..." : profilePhotoUrl ? "Change Photo" : "Upload Photo"}
                  </Button>
                  {profilePhotoUrl ? (
                    <button type="button" onClick={() => updateField("profileImage", "")} className="text-xs font-medium text-rose-600 hover:underline">
                      Remove photo
                    </button>
                  ) : null}
                </div>
              ) : null}
              <div className="min-w-0 flex-1">
                <h2 className="text-xl font-bold text-slate-950 sm:text-2xl">{displayName}</h2>
                <p className="mt-0.5 text-sm font-medium text-slate-600">{farmName}</p>
                <div className="mt-2 flex flex-wrap items-center gap-2">
                  <StatusBadge className="border-0 bg-emerald-100 text-emerald-800">Farmer</StatusBadge>
                  <StatusBadge className={isFarmVerified ? "border-0 bg-emerald-100 text-emerald-800" : "border-0 bg-amber-100 text-amber-800"}>
                    {isFarmVerified ? "Verified Farm" : "Verification pending"}
                  </StatusBadge>
                  {memberSince ? <span className="text-xs text-slate-500">Member since {memberSince}</span> : null}
                </div>
              </div>
              <div className="flex flex-wrap gap-2">
                <div className="rounded-xl border border-amber-200 bg-amber-50 px-3 py-2 text-center">
                  <div className="flex items-center justify-center gap-1 text-sm font-bold text-amber-700"><Star className="h-4 w-4 fill-current" />{rating.toFixed(1)}</div>
                  <p className="mt-0.5 text-[11px] text-amber-800">{ratingCount} reviews</p>
                </div>
                <div className="rounded-xl border border-emerald-200 bg-emerald-50 px-3 py-2 text-center">
                  <p className="text-lg font-extrabold text-emerald-800">{trustScore}/100</p>
                  <p className="text-[11px] text-emerald-700">AgriConnect Score</p>
                </div>
              </div>
            </CardContent>
          </Card>

          <Card className="rounded-2xl border-slate-200 shadow-sm">
            <CardHeader className="pb-3">
              <CardTitle className="flex items-center gap-3 text-lg"><span className="flex h-10 w-10 items-center justify-center rounded-full bg-emerald-100 text-emerald-700"><User className="h-5 w-5" /></span>Personal & Contact Information</CardTitle>
              <CardDescription>Your registered owner name and farmer contact details.</CardDescription>
            </CardHeader>
            <CardContent className="grid gap-4 px-5 pb-5 sm:grid-cols-2">
              <div>
                <label className="mb-1.5 block text-xs font-semibold text-slate-700">Full Name *</label>
                {editing ? <Input value={form.ownerName} onChange={(e) => updateField("ownerName", e.target.value)} /> : <DetailField label="" value={form.ownerName} />}
              </div>
              <div>
                <label className="mb-1.5 block text-xs font-semibold text-slate-700">Email Address</label>
                {editing ? <Input type="email" value={form.email} onChange={(e) => updateField("email", e.target.value)} /> : <DetailField label="" value={form.email || account.email || ""} icon={Mail} />}
              </div>
              <div>
                <label className="mb-1.5 block text-xs font-semibold text-slate-700">Phone Number</label>
                {editing ? <Input type="tel" value={form.phone} onChange={(e) => updateField("phone", e.target.value)} /> : <DetailField label="" value={form.phone} icon={Phone} />}
              </div>
              <div>
                <label className="mb-1.5 block text-xs font-semibold text-slate-700">Account Email (login)</label>
                <DetailField label="" value={account.email || sessionUser.email || ""} icon={Mail} />
              </div>
            </CardContent>
          </Card>

          <Card className="rounded-2xl border-slate-200 shadow-sm">
            <CardHeader className="pb-3">
              <CardTitle className="flex items-center gap-3 text-lg"><span className="flex h-10 w-10 items-center justify-center rounded-full bg-emerald-100 text-emerald-700"><MapPin className="h-5 w-5" /></span>Farm Details & Location</CardTitle>
              <CardDescription>Keep your farm identity and pickup location accurate for orders and deliveries.</CardDescription>
            </CardHeader>
            <CardContent className="grid gap-4 px-5 pb-5 sm:grid-cols-2">
              {[
                ["farmName", "Farm Name", Store],
                ["farmAddress", "Farm Address", MapPin],
                ["farmVillage", "Farm Village / Locality", MapPin],
                ["farmTaluk", "Farm Taluk", MapPin],
                ["city", "City / District", MapPin],
              ].map(([key, label, Icon]: any) => (
                <div key={key}>
                  <label className="mb-1.5 block text-xs font-semibold text-slate-700">{label}</label>
                  {editing ? <Input value={form[key as keyof FarmerProfileForm]} onChange={(e) => updateField(key, e.target.value)} /> : <DetailField label="" value={form[key as keyof FarmerProfileForm]} icon={Icon} />}
                </div>
              ))}
              {crops.length > 0 ? (
                <div className="sm:col-span-2">
                  <p className="mb-2 text-xs font-semibold text-slate-700">Crops Grown</p>
                  <div className="flex flex-wrap gap-2">
                    {crops.map((crop: any, index: number) => <StatusBadge key={index} variant="secondary">{String(crop?.name || crop)}</StatusBadge>)}
                  </div>
                </div>
              ) : null}
            </CardContent>
          </Card>

          <Card className="rounded-2xl border-slate-200 shadow-sm">
            <CardHeader className="pb-3">
              <CardTitle className="flex items-center gap-3 text-lg"><span className="flex h-10 w-10 items-center justify-center rounded-full bg-emerald-100 text-emerald-700"><Truck className="h-5 w-5" /></span>Pickup & Delivery Information</CardTitle>
              <CardDescription>Information used by customers and logistics partners to coordinate farm pickups.</CardDescription>
            </CardHeader>
            <CardContent className="grid gap-4 px-5 pb-5 sm:grid-cols-2">
              <div>
                <label className="mb-1.5 block text-xs font-semibold text-slate-700">Weekly Pickup Window</label>
                {editing ? <Input value={form.weeklyPickupWindow} onChange={(e) => updateField("weeklyPickupWindow", e.target.value)} placeholder="e.g. Mon - Thu, 6 AM - 11 AM" /> : <DetailField label="" value={form.weeklyPickupWindow} icon={CalendarClock} />}
              </div>
              <div className="sm:col-span-2">
                <label className="mb-1.5 block text-xs font-semibold text-slate-700">Pickup Instructions</label>
                {editing ? <Input value={form.pickupInstructions} onChange={(e) => updateField("pickupInstructions", e.target.value)} placeholder="Landmark, gate details or contact instructions" /> : <DetailField label="" value={form.pickupInstructions} icon={Truck} />}
              </div>
            </CardContent>
          </Card>
        </div>

        <aside className="space-y-4">
          <Card className="rounded-2xl border-slate-200 shadow-sm">
            <CardHeader className="pb-2"><CardTitle className="flex items-center gap-3 text-lg"><span className="flex h-10 w-10 items-center justify-center rounded-full bg-emerald-100 text-emerald-700"><ShieldCheck className="h-5 w-5" /></span>Account & Verification</CardTitle></CardHeader>
            <CardContent className="space-y-3 px-5 pb-5">
              <div className="flex items-center justify-between gap-3 border-b border-slate-100 pb-3">
                <span className="flex items-center gap-2 text-sm font-medium"><CheckCircle2 className="h-4 w-4 text-emerald-700" />Account status</span>
                <StatusBadge className={isAccountActive ? "border-0 bg-emerald-100 text-emerald-800" : "border-0 bg-red-100 text-red-800"}>{isAccountActive ? "Active" : "Inactive"}</StatusBadge>
              </div>
              <div className="flex items-center justify-between gap-3 border-b border-slate-100 pb-3">
                <span className="flex items-center gap-2 text-sm font-medium"><Mail className="h-4 w-4 text-emerald-700" />Login email</span>
                <StatusBadge className={isEmailVerified ? "border-0 bg-emerald-100 text-emerald-800" : "border-0 bg-amber-100 text-amber-800"}>{isEmailVerified ? "Verified" : "Unverified"}</StatusBadge>
              </div>
              <div className="flex items-center justify-between gap-3">
                <span className="flex items-center gap-2 text-sm font-medium"><Phone className="h-4 w-4 text-emerald-700" />Phone verification</span>
                <StatusBadge className={isPhoneVerified ? "border-0 bg-emerald-100 text-emerald-800" : "border-0 bg-slate-100 text-slate-700"}>{isPhoneVerified ? "Verified" : form.phone ? "On file" : "Not added"}</StatusBadge>
              </div>
              <div className="mt-2 rounded-xl border border-emerald-200 bg-emerald-50/70 p-3">
                <div className="flex items-center justify-between"><span className="text-xs font-semibold text-emerald-800">Farm verification</span><StatusBadge className={isFarmVerified ? "border-0 bg-emerald-100 text-emerald-800" : "border-0 bg-amber-100 text-amber-800"}>{isFarmVerified ? "Verified" : "Pending"}</StatusBadge></div>
                <p className="mt-1 text-xs text-emerald-800">Farm verification status is read from your registered farmer profile.</p>
              </div>
            </CardContent>
          </Card>

          <Card className="rounded-2xl border-slate-200 shadow-sm">
            <CardHeader className="pb-2"><CardTitle className="flex items-center gap-3 text-lg"><span className="flex h-10 w-10 items-center justify-center rounded-full bg-amber-100 text-amber-700"><Star className="h-5 w-5" /></span>Farmer Performance</CardTitle></CardHeader>
            <CardContent className="space-y-3 px-5 pb-5">
              <div className="grid grid-cols-2 gap-2">
                <div className="rounded-xl border border-amber-200 bg-amber-50 p-3">
                  <p className="text-xs font-semibold text-amber-800">Average rating</p>
                  <p className="mt-1 text-2xl font-extrabold text-amber-700">{rating.toFixed(1)} / 5</p>
                  <p className="text-[11px] text-amber-800">{ratingCount} customer reviews</p>
                </div>
                <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-3">
                  <p className="text-xs font-semibold text-emerald-800">AgriConnect Score</p>
                  <p className="mt-1 text-2xl font-extrabold text-emerald-800">{trustScore}/100</p>
                  <Link href="/farmer/agri-score" className="text-[11px] font-semibold text-emerald-700 hover:underline">View score</Link>
                </div>
                <div className="col-span-2 rounded-xl border border-slate-200 bg-slate-50 p-3">
                  <div className="flex items-center justify-between gap-3">
                    <p className="text-xs font-semibold text-slate-700">Profile completeness</p>
                    <p className="text-sm font-extrabold text-slate-900">{completion}%</p>
                  </div>
                  <div className="mt-2 h-2 overflow-hidden rounded-full bg-slate-200">
                    <div className="h-full rounded-full bg-emerald-600 transition-all" style={{ width: `${completion}%` }} />
                  </div>
                  <p className="mt-1.5 text-[11px] text-slate-500">Based on the owner, contact, farm location and pickup details provided.</p>
                </div>
              </div>
              {scoreQuery.isError ? <p className="text-xs text-slate-500">Score information is currently unavailable.</p> : null}
              <Link href="/farmer/reviews" className="flex items-center justify-between rounded-lg border border-slate-200 px-3 py-2 text-sm font-semibold text-slate-700 hover:border-emerald-300 hover:text-emerald-700">
                Ratings & Reviews <ChevronRight className="h-4 w-4" />
              </Link>
            </CardContent>
          </Card>

          <Card className="rounded-2xl border-slate-200 shadow-sm">
            <CardHeader className="pb-2"><CardTitle className="text-base">Quick Actions</CardTitle></CardHeader>
            <CardContent className="space-y-1 px-4 pb-4">
              {[
                { href: "/farmer/dashboard", label: "Dashboard", icon: User },
                { href: "/farmer/products", label: "My Products", icon: Package },
                { href: "/farmer/orders", label: "Customer Orders", icon: Truck },
                { href: "/farmer/settings", label: "Settings", icon: Wallet },
                { href: "/farmer/security", label: "Security", icon: LockKeyhole },
              ].map(({ href, label, icon: Icon }) => (
                <Link key={href} href={href} className="flex items-center gap-3 rounded-lg px-2 py-2.5 text-sm font-semibold text-slate-700 transition hover:bg-emerald-50 hover:text-emerald-800">
                  <Icon className="h-4 w-4 text-emerald-700" /><span className="flex-1">{label}</span><ChevronRight className="h-4 w-4 text-slate-400" />
                </Link>
              ))}
            </CardContent>
          </Card>
        </aside>
      </div>
    </div>
  );
}
