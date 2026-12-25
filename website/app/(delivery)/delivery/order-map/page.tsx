"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useSession } from "next-auth/react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle,
  Crosshair,
  PackageCheck,
  QrCode,
  Loader2,
  MapPin,
  Navigation,
  Phone,
  RefreshCw,
  Route,
  Search,
} from "lucide-react";
import toast from "react-hot-toast";
import { Badge } from "../../../components/ui/badge";
import { Button } from "../../../components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "../../../components/ui/card";
import { Map } from "../../../components/shared/map";
import { api } from "../../../lib/api/client";
import { DeliveryDistances } from "../../../components/delivery/delivery-distances";

const READY_STATUSES = ["ready_for_delivery", "assigned"];
const ACCEPTED_STATUSES = ["accepted", "picked_up", "in_transit", "dispatched"];
const HIDDEN_STATUSES = ["delivered", "cancelled", "refunded", "failed"];
const RADIUS_OPTIONS = [5, 10, 20, 25, 50] as const;
const FALLBACK_CENTER = { lat: 11.1271, lng: 78.6569 };

type RadiusFilter = number | "all";

const asArray = (value: any): any[] => Array.isArray(value) ? value : [];

const formatAddress = (addr: any) => {
  if (!addr || typeof addr === "string") return addr || "Address unavailable";
  return [
    addr.addressLine1 || addr.address_line1,
    addr.addressLine2 || addr.address_line2,
    addr.city,
    addr.state,
    addr.zipCode || addr.zip_code,
  ].filter(Boolean).join(", ") || "Address unavailable";
};

const getOrderId = (delivery: any) => String(delivery?.orderId || delivery?.order?.id || delivery?.id || delivery?._id || "");
const getDisplayOrderId = (delivery: any) => String(
  delivery?.orderNumber
  || delivery?.orderCode
  || delivery?.order?.orderNumber
  || delivery?.order?.orderCode
  || (typeof delivery?.orderId === "string" && /^ORD[-_]/i.test(delivery.orderId) ? delivery.orderId : "")
  || delivery?.orderId
  || delivery?.order?.id
  || delivery?.id
  || delivery?._id
  || "Order ID unavailable"
);

const getAssignmentId = (delivery: any) => (
  delivery?.assignmentId
  || (delivery?.id && delivery?.orderId && String(delivery.id) !== String(delivery.orderId) ? delivery.id : null)
);

const getStatus = (delivery: any) => String(delivery?.status || delivery?.orderStatus || "").toLowerCase();

const canAcceptOrder = (order: any) => READY_STATUSES.includes(getStatus(order)) && !ACCEPTED_STATUSES.includes(getStatus(order));

const getDeliveryAddress = (delivery: any) => (
  delivery?.deliveryAddress
  || delivery?.order?.deliveryAddress
  || delivery?.address
  || delivery?.customer?.address
);

const isValidCoordinate = (lat: number, lng: number) => (
  Number.isFinite(lat)
  && Number.isFinite(lng)
  && Math.abs(lat) <= 90
  && Math.abs(lng) <= 180
);

const isLikelyIndiaCoordinate = (lat: number, lng: number) => (
  lat >= 6
  && lat <= 38
  && lng >= 68
  && lng <= 98
);

const normalizeCoordinate = (lat: number, lng: number): { lat: number; lng: number } | null => {
  if (!isValidCoordinate(lat, lng)) {
    return isValidCoordinate(lng, lat) ? { lat: lng, lng: lat } : null;
  }

  // Some backend payloads store GeoJSON-style coordinates as [lat, lng]
  // instead of [lng, lat]. For this India-focused app, prefer the orientation
  // that lands inside India when only the swapped value makes geographic sense.
  if (!isLikelyIndiaCoordinate(lat, lng) && isLikelyIndiaCoordinate(lng, lat)) {
    return { lat: lng, lng: lat };
  }

  return { lat, lng };
};

const getCoordinates = (delivery: any): { lat: number; lng: number } | null => {
  const address = getDeliveryAddress(delivery);
  const location = address?.location || address?.deliveryLocation || address?.geo || delivery?.location || address;

  if (Array.isArray(location?.coordinates) && location.coordinates.length >= 2) {
    return normalizeCoordinate(Number(location.coordinates[1]), Number(location.coordinates[0]));
  }

  if (location?.latitude != null && location?.longitude != null) {
    return normalizeCoordinate(Number(location.latitude), Number(location.longitude));
  }

  if (location?.lat != null && location?.lng != null) {
    return normalizeCoordinate(Number(location.lat), Number(location.lng));
  }

  if (delivery?.latitude != null && delivery?.longitude != null) {
    return normalizeCoordinate(Number(delivery.latitude), Number(delivery.longitude));
  }

  return null;
};

const distanceBetweenKm = (a: { lat: number; lng: number }, b: { lat: number; lng: number }) => {
  const radians = Math.PI / 180;
  const dLat = (b.lat - a.lat) * radians;
  const dLng = (b.lng - a.lng) * radians;
  const value = Math.sin(dLat / 2) ** 2
    + Math.cos(a.lat * radians) * Math.cos(b.lat * radians) * Math.sin(dLng / 2) ** 2;
  return 6371 * 2 * Math.atan2(Math.sqrt(value), Math.sqrt(1 - value));
};

const contactCustomer = (phone?: string) => {
  if (!phone) {
    toast.error("Customer phone number is not available");
    return;
  }
  window.location.href = `tel:${phone.replace(/[^\d+]/g, "")}`;
};

export default function DeliveryOrderMapPage({ compact = false }: { compact?: boolean }) {
  const queryClient = useQueryClient();
  const router = useRouter();
  const { data: session } = useSession();
  const accessToken = (session as any)?.accessToken;
  const [radiusKm, setRadiusKm] = useState<RadiusFilter>(10);
  const [customRadiusInput, setCustomRadiusInput] = useState("");
  const [liveLocation, setLiveLocation] = useState<{ lat: number; lng: number } | null>(null);
  const [locationLoading, setLocationLoading] = useState(false);
  const [locationError, setLocationError] = useState(false);
  const [locationUpdatedAt, setLocationUpdatedAt] = useState<Date | null>(null);
  const [selectedOrderId, setSelectedOrderId] = useState<string | null>(null);
  const [acceptingOrderId, setAcceptingOrderId] = useState<string | null>(null);
  const [acceptingRoute, setAcceptingRoute] = useState(false);
  const [processingOrder, setProcessingOrder] = useState(false);
  const [selectedRouteOrderIds, setSelectedRouteOrderIds] = useState<string[]>([]);
  const lastLocationSyncAt = useRef(0);

  const todayQuery = useQuery({
    queryKey: ["deliveryToday"],
    queryFn: () => api.get("/delivery/me/today"),
    enabled: Boolean(accessToken),
  });

  const dashboardQuery = useQuery({
    queryKey: ["deliveryDashboardFallback"],
    queryFn: () => api.get("/delivery/me/dashboard"),
    enabled: Boolean(accessToken),
    retry: 1,
  });

  const assignmentsQuery = useQuery({
    queryKey: ["deliveryAssignments"],
    queryFn: () => api.get("/delivery/assignments", { params: { status: "all", limit: 100 } }),
    enabled: Boolean(accessToken),
    retry: 1,
  });

  const applyCustomRadius = () => {
    const parsed = Number(customRadiusInput);
    if (!Number.isFinite(parsed) || parsed < 1 || parsed > 500) {
      toast.error("Enter a radius between 1 and 500 km");
      return;
    }
    setRadiusKm(parsed);
    toast.success(`Showing orders within ${parsed} km`);
  };

  const nearbyOrigin = liveLocation || (radiusKm === "all" ? FALLBACK_CENTER : null);

  const nearbyQuery = useQuery({
    queryKey: ["deliveryNearbyOrders", nearbyOrigin, radiusKm],
    queryFn: () => api.get("/delivery/nearby-orders", {
      params: {
        lat: nearbyOrigin?.lat,
        lng: nearbyOrigin?.lng,
        radius: radiusKm === "all" ? 0 : radiusKm,
        limit: 100,
      },
    }),
    enabled: Boolean(accessToken && nearbyOrigin),
    retry: 1,
  });

  const refetchOrders = async () => {
    await Promise.all([
      todayQuery.refetch(),
      dashboardQuery.refetch(),
      assignmentsQuery.refetch(),
      nearbyQuery.refetch(),
      queryClient.invalidateQueries({ queryKey: ["deliveryToday"] }),
      queryClient.invalidateQueries({ queryKey: ["deliveryAssignments"] }),
    ]);
  };

  const updateLivePosition = (position: GeolocationPosition) => {
    const nextLocation = { lat: position.coords.latitude, lng: position.coords.longitude };
    setLiveLocation(nextLocation);
    setLocationUpdatedAt(new Date());
    setLocationError(false);

    const now = Date.now();
    if (accessToken && now - lastLocationSyncAt.current >= 10000) {
      lastLocationSyncAt.current = now;
      void api.put("/delivery/me/location", {
        latitude: nextLocation.lat,
        longitude: nextLocation.lng,
        accuracy: position.coords.accuracy,
      }).catch(() => {});
    }
  };

  const requestLiveLocation = () => {
    if (!navigator.geolocation) {
      setLocationError(true);
      return;
    }

    setLocationLoading(true);
    navigator.geolocation.getCurrentPosition(
      (position) => {
        updateLivePosition(position);
        setLocationLoading(false);
      },
      () => {
        setLocationError(true);
        setLocationLoading(false);
      },
      { enableHighAccuracy: true, timeout: 20000, maximumAge: 0 }
    );
  };

  useEffect(() => {
    requestLiveLocation();
    if (!navigator.geolocation) return;

    const watchId = navigator.geolocation.watchPosition(
      updateLivePosition,
      () => setLocationError(true),
      { enableHighAccuracy: true, timeout: 20000, maximumAge: 0 }
    );

    return () => navigator.geolocation.clearWatch(watchId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [accessToken]);

  const allOrders = useMemo(() => {
    const todayOrders = asArray(todayQuery.data?.data?.deliveries || todayQuery.data?.deliveries || todayQuery.data?.data);
    const assignmentOrders = asArray(
      assignmentsQuery.data?.data?.assignments
      || assignmentsQuery.data?.data?.deliveries
      || assignmentsQuery.data?.data?.data
      || assignmentsQuery.data?.assignments
      || assignmentsQuery.data?.data
    );
    const nearbyOrders = asArray(nearbyQuery.data?.data?.orders || nearbyQuery.data?.orders || nearbyQuery.data?.data);
    const merged = new globalThis.Map<string, any>();

    // Nearby endpoint returns only unassigned ready orders; today/assignments
    // endpoints return only this authenticated partner's own jobs.
    [...nearbyOrders, ...assignmentOrders, ...todayOrders].forEach((order) => {
      const id = getOrderId(order);
      if (!id || merged.has(id)) return;
      merged.set(id, order);
    });

    return [...merged.values()];
  }, [assignmentsQuery.data, nearbyQuery.data, todayQuery.data]);

  const visibleOrders = useMemo(() => (
    allOrders
      .filter((order) => !HIDDEN_STATUSES.includes(getStatus(order)))
      // Radius limits only the unassigned marketplace. Existing jobs owned by
      // this partner remain visible even when outside the discovery radius.
      .filter((order) => !canAcceptOrder(order) || radiusKm === "all" || (() => {
        const coords = getCoordinates(order);
        if (!liveLocation || !coords) return true;
        return distanceBetweenKm(liveLocation, coords) <= radiusKm;
      })())
      .map((order) => {
        const coordinates = getCoordinates(order);
        const distanceFromPartnerKm = liveLocation && coordinates
          ? distanceBetweenKm(liveLocation, coordinates)
          : Number(order.distance ?? order.distanceFromPartnerKm);
        return {
          ...order,
          mapCoordinates: coordinates,
          distanceFromPartnerKm: Number.isFinite(distanceFromPartnerKm) ? distanceFromPartnerKm : null,
        };
      })
      .filter((order) => !canAcceptOrder(order) || radiusKm === "all" || !liveLocation || order.distanceFromPartnerKm == null || order.distanceFromPartnerKm <= radiusKm)
      .sort((a, b) => Number(a.distanceFromPartnerKm ?? 9999) - Number(b.distanceFromPartnerKm ?? 9999))
  ), [allOrders, liveLocation, radiusKm]);

  const acceptReadyOrders = useMemo(() => visibleOrders.filter(canAcceptOrder), [visibleOrders]);
  const selectedRouteOrders = useMemo(() => visibleOrders.filter((order) => selectedRouteOrderIds.includes(getOrderId(order))), [visibleOrders, selectedRouteOrderIds]);
  const selectableRouteOrders = useMemo(() => visibleOrders.filter(canAcceptOrder), [visibleOrders]);
  const toggleRouteOrder = (orderId: string) => setSelectedRouteOrderIds((current) => current.includes(orderId) ? current.filter((id) => id !== orderId) : [...current, orderId]);
  const handleProceedToRoute = async () => {
    if (!selectedRouteOrderIds.length) { toast.error("Select at least one order to build your route"); return; }
    setAcceptingRoute(true);
    try {
      for (const order of selectedRouteOrders) {
        if (!canAcceptOrder(order)) continue;
        const orderId = getOrderId(order); const assignmentId = getAssignmentId(order);
        const response = assignmentId ? await api.put("/delivery/assignments/" + assignmentId + "/accept") : await api.put("/delivery/orders/" + orderId + "/accept");
        if (response?.success === false) throw new Error(response?.detail || "Could not accept " + orderId);
      }
      await refetchOrders();
      router.push("/delivery/route?orderIds=" + encodeURIComponent(selectedRouteOrderIds.join(",")));
    } catch (error: any) { toast.error(error?.message || "Could not prepare the selected route"); }
    finally { setAcceptingRoute(false); }
  };

  const selectedOrder = visibleOrders.find((order) => getOrderId(order) === selectedOrderId) || visibleOrders[0] || null;

  const mapMarkers = useMemo(() => visibleOrders.map((order, index) => {
    const coordinates = order.mapCoordinates;
    const address = formatAddress(getDeliveryAddress(order));
    return {
      id: getOrderId(order),
      lat: coordinates?.lat,
      lng: coordinates?.lng,
      title: `${index + 1}. ${order.customerName || order.orderNumber || "Delivery order"}`,
      info: `${address}${order.distanceFromPartnerKm != null ? ` - ${order.distanceFromPartnerKm.toFixed(1)} km` : ""}`,
      address,
    };
  }), [visibleOrders]);

  const handleAccept = async (order: any) => {
    const orderId = getOrderId(order);
    const assignmentId = getAssignmentId(order);
    if (!orderId) {
      toast.error("Order id is not available");
      return;
    }

    setAcceptingOrderId(orderId);
    try {
      const res = order?.isMarketplaceJob && order?.jobId
        ? await api.post(`/delivery/jobs/${order.jobId}/accept`)
        : assignmentId
          ? await api.put(`/delivery/assignments/${assignmentId}/accept`)
          : await api.put(`/delivery/orders/${orderId}/accept`);

      if (res?.success === false) {
        toast.error(res?.detail || "Failed to accept order");
        return;
      }

      toast.success("Order accepted");
      await refetchOrders();
    } catch (err: any) {
      toast.error(err?.message || "Failed to accept order");
    } finally {
      setAcceptingOrderId(null);
    }
  };

  const handleAcceptRoute = async () => {
    if (!acceptReadyOrders.length) {
      toast.error("No ready orders are available in this map view");
      return;
    }

    setAcceptingRoute(true);
    try {
      for (const order of acceptReadyOrders) {
        await handleAccept(order);
      }
      toast.success(`${acceptReadyOrders.length} order${acceptReadyOrders.length > 1 ? "s" : ""} accepted`);
    } finally {
      setAcceptingRoute(false);
    }
  };

  const refreshDeliveryData = async () => {
    await Promise.all([
      todayQuery.refetch(),
      dashboardQuery.refetch(),
      assignmentsQuery.refetch(),
      nearbyQuery.refetch(),
      queryClient.invalidateQueries({ queryKey: ["deliveryDashboardFallback"] }),
    ]);
  };

  const handleSelectedWorkflowAction = async (action: "pickup" | "dispatch" | "deliver") => {
    if (!selectedOrder) return;
    const assignmentId = getAssignmentId(selectedOrder);
    if (!assignmentId) {
      toast.error("A delivery assignment is required for this action.");
      return;
    }
    let otp = "";
    if (action === "deliver") {
      const entered = window.prompt("Enter the customer's 6-digit delivery OTP. If QR was already verified, leave blank.");
      if (entered === null) return;
      otp = entered.trim();
      if (otp && !/^\\d{6}$/.test(otp)) {
        toast.error("Enter a valid 6-digit delivery OTP.");
        return;
      }
    }
    setProcessingOrder(true);
    try {
      const response = action === "pickup"
        ? await api.put(`/delivery/assignments/${assignmentId}/pickup`)
        : await api.put(`/delivery/assignments/${assignmentId}/deliver`, action === "deliver" ? { otp } : undefined);
      if (response?.success === false) throw new Error(response?.detail || "Could not update delivery");
      toast.success(action === "pickup" ? "Pickup confirmed" : action === "dispatch" ? "Order dispatched and now in transit" : "Delivery completed");
      await refreshDeliveryData();
    } catch (error: any) {
      toast.error(error?.message || "Could not update delivery");
    } finally {
      setProcessingOrder(false);
    }
  };

  const isLoading = todayQuery.isLoading || assignmentsQuery.isLoading;
  const routeOrderIds = acceptReadyOrders.map(getOrderId).filter(Boolean);
  const routeHref = `/delivery/route?orderIds=${encodeURIComponent(routeOrderIds.join(","))}${radiusKm === "all" ? "" : `&radius=${radiusKm}`}`;
  const radiusLabel = radiusKm === "all" ? "All" : `${radiusKm} km`;
  const mapCenter = selectedOrder?.mapCoordinates || liveLocation || FALLBACK_CENTER;

  return (
    <div className="space-y-6">
      {!compact && <div className="delivery-page-header flex flex-col gap-4 lg:flex-row lg:items-end lg:justify-between">
        <div>
          <p className="text-sm font-medium text-primary">Delivery workbench</p>
          <h1 className="delivery-page-title text-3xl font-semibold tracking-tight">Order Map</h1>
          <p className="mt-1 text-sm text-muted-foreground">View available delivery orders by location and accept them from one place.</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <label className="sr-only" htmlFor="delivery-custom-radius">Enter radius in kilometres</label>
          <div className="relative h-9 w-[190px] min-w-[160px] shrink-0">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
            <input
              id="delivery-custom-radius"
              type="number"
              min="1"
              max="500"
              step="0.5"
              inputMode="decimal"
              value={customRadiusInput}
              onChange={(event) => setCustomRadiusInput(event.target.value)}
              onKeyDown={(event) => { if (event.key === "Enter") applyCustomRadius(); }}
              placeholder="Enter custom KM"
              aria-label="Enter custom radius in kilometres and press Enter"
              className="h-9 w-full rounded-md border border-slate-300 bg-white pl-9 pr-10 text-left text-sm font-medium outline-none transition placeholder:text-slate-400 focus:border-emerald-600 focus:ring-2 focus:ring-emerald-100"
            />
            <span className="pointer-events-none absolute right-3 top-1/2 -translate-y-1/2 text-xs font-semibold text-slate-500">KM</span>
          </div>
          {RADIUS_OPTIONS.map((distance) => (
            <Button
              key={distance}
              size="sm"
              variant={radiusKm === distance ? "default" : "outline"}
              onClick={() => setRadiusKm(distance)}
            >
              {distance} km
            </Button>
          ))}
          <Button
            size="sm"
            variant={radiusKm === "all" ? "default" : "outline"}
            onClick={() => setRadiusKm("all")}
          >
            All
          </Button>
          <Button size="sm" variant="outline" onClick={requestLiveLocation} disabled={locationLoading}>
            {locationLoading ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <Crosshair className="mr-1.5 h-4 w-4" />}
            Locate
          </Button>
          <Button size="sm" variant="outline" onClick={refetchOrders}>
            <RefreshCw className="mr-1.5 h-4 w-4" />
            Refresh
          </Button>
        </div>
      </div>}

      {!compact && <div className="grid gap-4 md:grid-cols-3">
        <Card>
          <CardContent className="flex items-center justify-between p-4">
            <div>
              <p className="text-sm text-muted-foreground">Available</p>
              <p className="text-2xl font-bold">{visibleOrders.length}</p>
            </div>
            <MapPin className="h-5 w-5 text-muted-foreground" />
          </CardContent>
        </Card>
        <Card>
          <CardContent className="flex items-center justify-between p-4">
            <div>
              <p className="text-sm text-muted-foreground">Radius</p>
              <p className="text-2xl font-bold">{radiusLabel}</p>
            </div>
            <Route className="h-5 w-5 text-muted-foreground" />
          </CardContent>
        </Card>
        <Card>
          <CardContent className="flex items-center justify-between p-4">
            <div>
              <p className="text-sm text-muted-foreground">Location</p>
              <p className="text-sm font-semibold">{liveLocation ? "Live GPS active" : locationError ? "Location unavailable" : "Waiting for GPS"}</p>
              {locationUpdatedAt && <p className="text-xs text-muted-foreground">{locationUpdatedAt.toLocaleTimeString()}</p>}
            </div>
            <Crosshair className="h-5 w-5 text-muted-foreground" />
          </CardContent>
        </Card>
      </div>}

      {compact && <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-emerald-100 bg-white p-3 shadow-sm">
        <div>
          <p className="text-sm font-semibold text-slate-900">Live Order Map</p>
          <p className="text-xs text-muted-foreground">{visibleOrders.length} orders within {radiusKm === "all" ? "all areas" : `${radiusKm} km`} · {liveLocation ? "GPS active" : "Waiting for location"}</p>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <label className="sr-only" htmlFor="delivery-custom-radius">Enter radius in kilometres</label>
          <div className="relative h-9 w-[190px] min-w-[160px] shrink-0">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-slate-400" />
            <input
              id="delivery-custom-radius"
              type="number"
              min="1"
              max="500"
              step="0.5"
              inputMode="decimal"
              value={customRadiusInput}
              onChange={(event) => setCustomRadiusInput(event.target.value)}
              onKeyDown={(event) => { if (event.key === "Enter") applyCustomRadius(); }}
              placeholder="Enter custom KM"
              aria-label="Enter custom radius in kilometres and press Enter"
              className="h-9 w-full rounded-md border border-slate-300 bg-white pl-9 pr-10 text-left text-sm font-medium outline-none transition placeholder:text-slate-400 focus:border-emerald-600 focus:ring-2 focus:ring-emerald-100"
            />
            <span className="pointer-events-none absolute right-3 top-1/2 -translate-y-1/2 text-xs font-semibold text-slate-500">KM</span>
          </div>
          {RADIUS_OPTIONS.map((distance) => <Button key={distance} size="sm" variant={radiusKm === distance ? "default" : "outline"} onClick={() => setRadiusKm(distance)}>{distance} km</Button>)}
          <Button size="sm" variant={radiusKm === "all" ? "default" : "outline"} onClick={() => setRadiusKm("all")}>All</Button>
          <Button size="sm" variant="outline" onClick={requestLiveLocation} disabled={locationLoading}>{locationLoading ? <Loader2 className="h-4 w-4 animate-spin" /> : <Crosshair className="h-4 w-4" />}<span className="ml-1">Locate</span></Button>
          <Button size="sm" variant="outline" onClick={refetchOrders}><RefreshCw className="mr-1 h-4 w-4" />Refresh</Button>
        </div>
      </div>}

            <div className={compact ? "grid gap-3 xl:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]" : "grid gap-6 xl:grid-cols-[minmax(0,1.45fr)_minmax(360px,0.8fr)]"}>
        <Card>
          <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div>
              <CardTitle>Available Order Locations</CardTitle>
              <CardDescription>Tap a marker or select an order to review before accepting.</CardDescription>
            </div>
            {routeOrderIds.length > 0 && (
              <Button asChild variant="outline" size="sm">
                <Link href={routeHref}>
                  <Navigation className="mr-1.5 h-4 w-4" />
                  Preview Route
                </Link>
              </Button>
            )}
          </CardHeader>
          <CardContent className="relative p-0">
            {isLoading ? (
              <div className={compact ? "h-[520px] animate-pulse rounded-b-lg bg-muted" : "h-[560px] animate-pulse rounded-b-lg bg-muted"} />
            ) : (
              <>
                <Map
                  center={mapCenter}
                  zoom={radiusKm === "all" ? 11 : Math.max(9, 14 - Math.round(Math.log2(Number(radiusKm) || 10) / 2))}
                  markers={mapMarkers}
                  trackUserLocation
                  userLocation={liveLocation}
                  circle={radiusKm === "all" ? undefined : { center: liveLocation || FALLBACK_CENTER, radiusKm }}
                  height={compact ? "520px" : "560px"}
                  onMarkerClick={(marker) => setSelectedOrderId(String(marker.id))}
                />
                {visibleOrders.length === 0 && (
                  <div className="pointer-events-none absolute inset-x-3 bottom-3 z-10 flex justify-center">
                    <div className="max-w-lg rounded-xl border border-amber-200 bg-white/95 px-4 py-3 text-center shadow-lg backdrop-blur">
                      <p className="text-sm font-semibold text-slate-900">
                        {liveLocation
                          ? radiusKm === "all" ? "No available delivery orders right now" : `No available orders within ${radiusKm} km`
                          : "Waiting for your current location"}
                      </p>
                      <p className="mt-1 text-xs text-slate-600">
                        {liveLocation
                          ? "The map and radius are still visible. Try a larger radius or refresh to check again."
                          : "Enable location access to draw the radius around you and find nearby orders."}
                      </p>
                      {locationError && <p className="mt-1 text-xs font-medium text-rose-600">Location permission is unavailable. Use Locate to try again.</p>}
                    </div>
                  </div>
                )}
              </>
            )}
          </CardContent>
        </Card>

        <div className={compact ? "min-w-0 space-y-3" : "space-y-4"}>
          <Card className="min-w-0 overflow-hidden">
            <CardHeader>
              <CardTitle>Selected Order</CardTitle>
              <CardDescription>Accept one order or build a route from all visible orders.</CardDescription>
            </CardHeader>
            <CardContent>
              {!selectedOrder ? (
                <p className="py-8 text-center text-sm text-muted-foreground">Select an order from the map or list.</p>
              ) : (
                <div className="space-y-4">
                  <div>
                    <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
                      <p className="min-w-0 break-words font-semibold">{selectedOrder.customerName || "Delivery order"}</p>
                      <Badge className="shrink-0" variant={canAcceptOrder(selectedOrder) ? "success" : "outline"}>{getStatus(selectedOrder).replace(/_/g, " ") || "unknown"}</Badge>
                    </div>
                    <p className="mt-1 break-all text-xs font-semibold text-emerald-800">Order ID: {getDisplayOrderId(selectedOrder)}</p>
                    <p className="mt-2 break-words text-sm text-muted-foreground">{formatAddress(getDeliveryAddress(selectedOrder))}</p>
                    {selectedOrder.distanceFromPartnerKm != null && (
                      <p className="mt-2 text-sm font-medium text-emerald-700">{selectedOrder.distanceFromPartnerKm.toFixed(1)} km from you</p>
                    )}
                    <DeliveryDistances delivery={selectedOrder} origin={liveLocation} />
                    {selectedOrder.totalAmount && (
                      <p className="mt-1 text-sm text-muted-foreground">Order value: Rs {selectedOrder.totalAmount}</p>
                    )}
                  </div>
                  <div className="space-y-2">
                    {canAcceptOrder(selectedOrder) && (
                      <Button className="w-full" onClick={() => handleAccept(selectedOrder)} disabled={acceptingOrderId === getOrderId(selectedOrder) || acceptingRoute}>
                        {acceptingOrderId === getOrderId(selectedOrder) ? <Loader2 className="mr-1.5 h-4 w-4 animate-spin" /> : <CheckCircle className="mr-1.5 h-4 w-4" />}
                        Accept Delivery
                      </Button>
                    )}
                    {getStatus(selectedOrder) === "accepted" && (
                      <Button className="w-full" onClick={() => handleSelectedWorkflowAction("pickup")} disabled={processingOrder}>
                        <PackageCheck className="mr-1.5 h-4 w-4" />Confirm Pickup
                      </Button>
                    )}
                    {getStatus(selectedOrder) === "picked_up" && (
                      <Button className="w-full" onClick={() => handleSelectedWorkflowAction("dispatch")} disabled={processingOrder}>
                        <Navigation className="mr-1.5 h-4 w-4" />Dispatch & Start Transit
                      </Button>
                    )}
                    {getStatus(selectedOrder) === "in_transit" && (
                      <Button className="w-full" onClick={() => handleSelectedWorkflowAction("deliver")} disabled={processingOrder}>
                        <CheckCircle className="mr-1.5 h-4 w-4" />Confirm Delivery (OTP)
                      </Button>
                    )}
                    <div className="flex flex-wrap gap-2">
                      <Button variant="outline" onClick={() => contactCustomer(selectedOrder.customerPhone || selectedOrder.customer?.phone)}>
                        <Phone className="mr-1.5 h-4 w-4" />Call Customer
                      </Button>
                      <Button asChild variant="outline">
                        <Link href={`/delivery/route?orderId=${encodeURIComponent(getOrderId(selectedOrder))}`}>
                          <Navigation className="mr-1.5 h-4 w-4" />Navigate
                        </Link>
                      </Button>
                    </div>
                  </div>
                </div>
              )}
            </CardContent>
          </Card>

          <Card className="min-w-0 overflow-hidden">
            <CardHeader>
              <div className="flex items-start justify-between gap-3">
                <div>
                  <CardTitle>Visible Orders</CardTitle>
                  <CardDescription>{radiusKm === "all" ? "Active orders — delivered and cancelled ones are hidden." : "Ready orders inside the current map radius."}</CardDescription>
                </div>
                <Button size="sm" onClick={handleAcceptRoute} disabled={!acceptReadyOrders.length || acceptingRoute}>
                  {acceptingRoute ? "Accepting..." : "Accept All"}
                </Button>
              </div>
            </CardHeader>
            <CardContent className="max-h-[520px] min-w-0 space-y-3 overflow-y-auto overflow-x-hidden">
              {visibleOrders.length === 0 ? (
                <p className="py-6 text-center text-sm text-muted-foreground">No orders to show.</p>
              ) : (
                visibleOrders.map((order, index) => {
                  const orderId = getOrderId(order);
                  const selected = orderId === selectedOrderId || (!selectedOrderId && index === 0);
                  return (
                    <div key={orderId} className="flex min-w-0 w-full items-start gap-2 rounded-lg border bg-white p-3">
                      <input type="checkbox" aria-label={`Add order ${getDisplayOrderId(order)} to route`} checked={selectedRouteOrderIds.includes(orderId)} disabled={!canAcceptOrder(order)} onChange={() => toggleRouteOrder(orderId)} className="mt-1 h-4 w-4 shrink-0 accent-emerald-600" />
                      <button type="button" onClick={() => setSelectedOrderId(orderId)} className="min-w-0 flex-1 text-left">
                        <div className="flex min-w-0 flex-wrap items-center justify-between gap-x-2 gap-y-1">
                          <p className="min-w-0 break-words text-sm font-semibold">{index + 1}. {order.customerName || "Delivery order"}</p>
                          <Badge className="shrink-0" variant={canAcceptOrder(order) ? "success" : "outline"}>{getStatus(order).replace(/_/g, " ") || "unknown"}</Badge>
                        </div>
                        <p className="mt-1 break-all text-xs font-semibold text-emerald-800">Order ID: {getDisplayOrderId(order)}</p>
                        <p className="mt-1 break-words text-xs text-muted-foreground">{formatAddress(getDeliveryAddress(order))}</p>
                        <div className="mt-2 flex min-w-0 flex-wrap items-center gap-2">
                          <DeliveryDistances delivery={order} origin={liveLocation} compact />
                          {order.distanceFromPartnerKm != null && <Badge variant="outline">{order.distanceFromPartnerKm.toFixed(1)} km</Badge>}
                        </div>
                      </button>
                    </div>
                  );
                })
              )}
            </CardContent>
          </Card>
        </div>
      </div>
      <Card className="border-emerald-200 bg-emerald-50/40">
        <CardHeader className="pb-3">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div><CardTitle>Selected Orders for Route</CardTitle><CardDescription>{selectedRouteOrderIds.length} selected · Choose nearby orders above, then continue to route planning.</CardDescription></div>
            <div className="flex flex-wrap gap-2">
              <Button variant="outline" size="sm" onClick={() => setSelectedRouteOrderIds(selectableRouteOrders.map(getOrderId))} disabled={!selectableRouteOrders.length}>Select All Available</Button>
              <Button variant="ghost" size="sm" onClick={() => setSelectedRouteOrderIds([])} disabled={!selectedRouteOrderIds.length}>Clear Selection</Button>
            </div>
          </div>
        </CardHeader>
        <CardContent className="space-y-3">
          {selectedRouteOrders.length ? <div className="grid gap-2 sm:grid-cols-2 xl:grid-cols-3">{selectedRouteOrders.map((order, index) => <div key={getOrderId(order)} className="flex items-center justify-between gap-2 rounded-lg border bg-white p-3"><div className="min-w-0"><p className="text-sm font-semibold">{index + 1}. {order.customerName || order.orderNumber || "Delivery order"}</p><p className="truncate text-xs text-muted-foreground">{formatAddress(getDeliveryAddress(order))}</p></div><Button size="sm" variant="ghost" onClick={() => toggleRouteOrder(getOrderId(order))}>Remove</Button></div>)}</div> : <p className="rounded-lg border border-dashed bg-white px-4 py-6 text-center text-sm text-muted-foreground">No orders selected. Select one or more available orders from the list to create a delivery route.</p>}
          <div className="flex flex-wrap items-center justify-between gap-3 border-t pt-3"><p className="text-xs text-muted-foreground">Selected ready orders will be accepted before opening the route. Existing accepted orders keep their current status.</p><Button onClick={handleProceedToRoute} disabled={!selectedRouteOrderIds.length || acceptingRoute}>{acceptingRoute ? "Preparing Route..." : "Proceed to Delivery Route (" + selectedRouteOrderIds.length + ")"}</Button></div>
        </CardContent>
      </Card>
    </div>
  );
}
