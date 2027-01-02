// website/components/shared/Map.tsx
"use client";

import { useEffect, useRef, useState } from "react";
import { setOptions, importLibrary } from "@googlemaps/js-api-loader";

// Google's Maps API logs a console.error when its Geocoder is denied (e.g.
// billing disabled on the key). The delivery map falls back to a key-free
// geocoder, so suppress only those billing/geocoder messages in the dev overlay.
if (typeof window !== "undefined") {
  const originalError = console.error.bind(console);
  (console as any).error = (...args: unknown[]) => {
    const message = args
      .map((a) => (a instanceof Error ? a.message : String(a)))
      .join(" ");
    if (message.includes("Geocoding Service") || message.includes("must enable Billing")) {
      return;
    }
    originalError(...args);
  };
}

interface MapProps {
  center?: { lat: number; lng: number };
  zoom?: number;
  markers?: Array<{
    id: string;
    lat?: number;
    lng?: number;
    title?: string;
    icon?: string;
    color?: string;
    label?: string;
    displayLabel?: string;
    info?: string;
    hoverInfo?: string;
    address?: string;
    routeKey?: string;
    markerType?: string;
  }>;
  route?: Array<{ lat: number; lng: number }>;
  routeSegments?: Array<{ id: string; points: Array<{ lat?: number; lng?: number; address?: string }>; color?: string; title?: string; info?: string }>;
  onMarkerClick?: (marker: any) => void;
  onRouteClick?: (route: any) => void;
  onMapClick?: (coords: { lat: number; lng: number }) => void;
  className?: string;
  height?: string | number;
  trackUserLocation?: boolean;
  userLocation?: { lat: number; lng: number } | null;
  circle?: { center: { lat: number; lng: number }; radiusKm: number };
  drawRoute?: boolean;
}

let optionsSet = false;

export function Map({
  center = { lat: 28.7041, lng: 77.1025 },
  zoom = 12,
  markers = [],
  route = [],
  routeSegments = [],
  onMarkerClick,
  onRouteClick,
  onMapClick,
  className = "",
  height = "400px",
  trackUserLocation = false,
  userLocation = null,
  circle,
  drawRoute = true,
}: MapProps) {
  const mapRef = useRef<HTMLDivElement>(null);
  const mapInstanceRef = useRef<any>(null);
  const userMarkerRef = useRef<any>(null);
  const userPosRef = useRef<{ lat: number; lng: number } | null>(null);
  const stopsRef = useRef<Array<{ lat: number; lng: number }>>([]);
  const routeLineRef = useRef<any>(null);
  const routeRequestIdRef = useRef(0);
  const originDrawnRef = useRef<{ lat: number; lng: number } | null>(null);
  const drawRouteRef = useRef<() => void>(() => {});
  const libsRef = useRef<any>(null);
  const markersRef = useRef<any[]>([]);
  const rendererRef = useRef<any>(null);
  const radiusCircleRef = useRef<any>(null);
  const locationButtonRef = useRef<HTMLButtonElement | null>(null);
  const fallbackFrameRef = useRef<HTMLIFrameElement | null>(null);
  const onMapClickRef = useRef(onMapClick);
  onMapClickRef.current = onMapClick;
  const onRouteClickRef = useRef(onRouteClick);
  onRouteClickRef.current = onRouteClick;
  const routeSegmentsRef = useRef<any[]>([]);
  const drawRouteEnabledRef = useRef(drawRoute);
  drawRouteEnabledRef.current = drawRoute;
  const [mapReady, setMapReady] = useState(false);
  const [mapLoadFailed, setMapLoadFailed] = useState(false);

  const apiKey = process.env.NEXT_PUBLIC_GOOGLE_MAPS_API_KEY;
  const hasGoogleMapsKey = Boolean(apiKey && apiKey.trim() && !apiKey.includes("your-google-maps"));

  // Create the map once (not on every marker/route change).
  useEffect(() => {
    if (!hasGoogleMapsKey || !mapRef.current) return;
    let cancelled = false;
    setMapLoadFailed(false);

    // Google can initialize the map object successfully and then reject map
    // tiles because the key is invalid, restricted, or billing/API access is
    // unavailable. Switch to the OpenStreetMap fallback in that case too.
    const previousAuthFailure = (window as any).gm_authFailure;
    (window as any).gm_authFailure = () => {
      setMapLoadFailed(true);
    };

    const initMap = async () => {
      try {
        if (!optionsSet) {
          setOptions({ key: apiKey as string, v: "weekly" });
          optionsSet = true;
        }

        const libs = await Promise.all([
          importLibrary("maps"),
          importLibrary("core"),
          importLibrary("marker"),
        ]);
        const [maps, core, marker] = libs;

        if (cancelled || !mapRef.current) return;

        libsRef.current = { maps, core, marker };

        const mapInstance = new maps.Map(mapRef.current, {
          center: { lat: center.lat, lng: center.lng },
          zoom: zoom,
          styles: [
            {
              featureType: "poi",
              elementType: "labels",
              stylers: [{ visibility: "off" }],
            },
          ],
          mapTypeControl: true,
          streetViewControl: false,
          fullscreenControl: true,
        });

        mapInstanceRef.current = mapInstance;

        const locationButton = document.createElement("button");
        locationButton.textContent = "Location";
        locationButton.style.cssText = `
          position: absolute;
          right: 10px;
          bottom: 20px;
          z-index: 1000;
          padding: 10px 14px;
          background: white;
          border: 1px solid #ccc;
          border-radius: 4px;
          cursor: pointer;
          font-size: 18px;
          box-shadow: 0 2px 6px rgba(0,0,0,0.3);
        `;

        locationButton.addEventListener("click", () => {
          if (navigator.geolocation) {
            navigator.geolocation.getCurrentPosition(
              (position) => {
                const pos = {
                  lat: position.coords.latitude,
                  lng: position.coords.longitude,
                };
                mapInstance.setCenter(pos);
                mapInstance.setZoom(15);
              },
              () => {
                return;
              }
            );
          }
        });

        locationButtonRef.current = locationButton;
        mapRef.current.appendChild(locationButton);

        mapInstance.addListener("click", (e: any) => {
          const lat = e?.latLng?.lat();
          const lng = e?.latLng?.lng();
          if (typeof lat === "number" && typeof lng === "number") {
            onMapClickRef.current?.({ lat, lng });
          }
        });

        setMapReady(true);
      } catch (error) {
        console.warn("Google Maps unavailable; using OpenStreetMap fallback.", error);
        if (!cancelled) setMapLoadFailed(true);
      }
    };

    initMap();

    return () => {
      cancelled = true;
      if ((window as any).gm_authFailure && (window as any).gm_authFailure !== previousAuthFailure) {
        (window as any).gm_authFailure = previousAuthFailure;
      }
      markersRef.current.forEach((m) => m.setMap(null));
      markersRef.current = [];
      if (rendererRef.current) {
        rendererRef.current.setMap(null);
        rendererRef.current = null;
      }
      if (radiusCircleRef.current) {
        radiusCircleRef.current.setMap(null);
        radiusCircleRef.current = null;
      }
      if (locationButtonRef.current && mapRef.current) {
        mapRef.current.removeChild(locationButtonRef.current);
      }
      locationButtonRef.current = null;
      if (userMarkerRef.current) {
        userMarkerRef.current.setMap(null);
        userMarkerRef.current = null;
      }
      mapInstanceRef.current = null;
      setMapReady(false);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hasGoogleMapsKey, apiKey]);

  const markersKey = JSON.stringify(markers);
  const routeKey = JSON.stringify(route);
  const routeSegmentsKey = JSON.stringify(routeSegments);
  const circleKey = JSON.stringify(circle);

  // Update markers + route polyline on the existing map (no map re-creation).
  // Markers that only provide an `address` (no lat/lng) are geocoded so delivery
  // stops still appear even when coordinates weren't stored.
  useEffect(() => {
    const mapInstance = mapInstanceRef.current;
    const libs = libsRef.current;
    if (!hasGoogleMapsKey || !mapReady || !mapInstance || !libs) return;

    const { maps: _maps, core, marker: markerLib } = libs;
    let cancelled = false;
    // Keep a monotonically increasing request id across effect executions.
    // React can rerun this effect as markers/geocoded points update; a local
    // counter resets on every run and permits stale route responses to win.
    const effectRequestId = ++routeRequestIdRef.current;

    const clearRouteLine = () => {
      const current = routeLineRef.current;
      const lines = Array.isArray(current) ? current : current ? [current] : [];
      lines.forEach((line:any) => {
        try { line.setMap(null); } catch { /* ignore stale map objects */ }
      });
      routeLineRef.current = null;
    };

    // Clear existing markers, directions and the auto-route.
    markersRef.current.forEach((m) => m.setMap(null));
    markersRef.current = [];
    if (rendererRef.current) {
      rendererRef.current.setMap(null);
      rendererRef.current = null;
    }
    // Keep the last valid road route visible while the replacement route is
    // being requested. Removing it before each network response causes the
    // visible route to blink during marker/GPS updates.
    stopsRef.current = [];
    originDrawnRef.current = null;

    // Draw an optimized driving route from the user's live location through the
    // delivery stops. Uses Google Directions when available (requires billing),
    // otherwise falls back to key-free OSRM routing so a route line still shows.
    const drawRouteNow = () => {
      if (cancelled) return;
      if (!drawRouteEnabledRef.current) return;
      const inst = mapInstanceRef.current;
      const l = libsRef.current;
      if (!inst || !l) return;
      const markerStops = stopsRef.current.filter(Boolean);
      // The explicit route prop is the single source of truth for this map.
      // Remove duplicate/consecutive coordinates before requesting directions;
      // marker coordinates must never be appended as a second route.
      const rawStops = route.length > 0 ? route : markerStops;
      const stops = rawStops.filter((point, index) => {
        if (!Number.isFinite(Number(point.lat)) || !Number.isFinite(Number(point.lng))) return false;
        const previous = rawStops[index - 1];
        return !previous || Math.abs(Number(previous.lat)-Number(point.lat)) > 0.00001 ||
          Math.abs(Number(previous.lng)-Number(point.lng)) > 0.00001;
      }).map((point) => ({lat:Number(point.lat),lng:Number(point.lng)}));
      if (stops.length === 0) return;
      const user = userPosRef.current;

      // An explicit route is an authoritative planned sequence (for example,
      // source warehouse -> optimized destination warehouses). Never prepend
      // the driver's live GPS to it: doing so creates a long detour and can
      // make the warehouse route look like several crossing journeys.
      if (route.length === 0 && trackUserLocation && !user) return;

      // Only use GPS as the origin when the caller has not supplied an
      // explicit route. The planned warehouse route always starts at its
      // source warehouse and follows its optimized stop order.
      if (route.length === 0 && user && originDrawnRef.current && routeLineRef.current) {
        const prev = originDrawnRef.current;
        const moved = Math.abs(prev.lat - user.lat) + Math.abs(prev.lng - user.lng);
        if (moved < 0.0005) return;
      }

      const requestId = ++routeRequestIdRef.current;
      const remainingStops = route.length >= 2 ? stops : markerStops;
      // A warehouse route may temporarily have no explicit coordinates while
      // address geocoding completes. In that case connect the ordered warehouse
      // markers; only prepend live GPS for maps explicitly tracking a user route.
      const points = route.length > 0
        ? remainingStops
        : trackUserLocation && user
          ? [user, ...remainingStops]
          : remainingStops;
      if (points.length < 2) return;
      const origin = { lat: points[0].lat, lng: points[0].lng };
      const destination = { lat: points[points.length - 1].lat, lng: points[points.length - 1].lng };
      const waypoints = points.slice(1, -1).map((p) => ({
        location: { lat: p.lat, lng: p.lng },
        stopover: true,
      }));

      const drawRoadRoute = async () => {
        const routeLegs = points.slice(0, -1).map((point, index) => ({
          from: point,
          to: points[index + 1],
        }));
        const renderedLines:any[] = [];
        const bounds = new libsRef.current.core.LatLngBounds();
        points.forEach((point:any) => bounds.extend(point));

        // Request each consecutive leg independently. A single multi-stop
        // request can return an incomplete geometry when one distant stop is
        // not routable; separate legs ensure later destinations are still
        // drawn even if one segment fails.
        for (const leg of routeLegs) {
          if (cancelled || requestId !== routeRequestIdRef.current) return;
          const coords = [
            leg.from.lng + "," + leg.from.lat,
            leg.to.lng + "," + leg.to.lat,
          ].join(";");
          const endpoints = [
            "https://router.project-osrm.org/route/v1/driving/" + coords + "?overview=full&geometries=geojson&steps=false&alternatives=false",
            "https://routing.openstreetmap.de/routed-car/route/v1/driving/" + coords + "?overview=full&geometries=geojson&steps=false&alternatives=false",
          ];
          let path:any[] = [];
          for (const endpoint of endpoints) {
            try {
              const response = await fetch(endpoint);
              if (!response.ok) throw new Error("Driving router returned " + response.status);
              const data = await response.json();
              const geometry = data?.code === "Ok" ? data?.routes?.[0]?.geometry?.coordinates : null;
              if (!Array.isArray(geometry) || geometry.length < 2) throw new Error("No road geometry");
              path = geometry.map((coordinate:number[]) => ({
                lat:Number(coordinate[1]),
                lng:Number(coordinate[0]),
              }));
              break;
            } catch {
              if (cancelled || requestId !== routeRequestIdRef.current) return;
            }
          }

          // If both road routers fail for this one leg, keep that connection
          // visible as a dashed fallback rather than silently cutting off all
          // remaining stops. The route panel still labels distance/ETA only
          // when a real driving result is available.
          const isRoadPath = path.length > 1;
          if (!isRoadPath) path = [leg.from, leg.to];
          const line = new _maps.Polyline({
            path,
            geodesic:false,
            strokeColor:isRoadPath ? "#2563EB" : "#64748B",
            strokeWeight:isRoadPath ? 6 : 4,
            strokeOpacity:isRoadPath ? 1 : 0.85,
            zIndex:1000,
            map:inst,
            ...(isRoadPath ? {} : { icons:[{
              icon:{path:"M 0,-1 0,1",strokeOpacity:1,scale:3,strokeColor:"#64748B"},
              offset:"0",
              repeat:"12px",
            }] }),
          });
          renderedLines.push(line);
          path.forEach((point:any)=>bounds.extend(point));
        }

        if (cancelled || requestId !== routeRequestIdRef.current) {
          renderedLines.forEach((line:any)=>line.setMap(null));
          return;
        }
        clearRouteLine();
        routeLineRef.current = renderedLines;
        markers
          .filter((marker:any) => marker.markerType === "partner" &&
            Number.isFinite(Number(marker.lat)) && Number.isFinite(Number(marker.lng)))
          .forEach((marker:any) => bounds.extend({
            lat:Number(marker.lat),
            lng:Number(marker.lng),
          }));
        inst.fitBounds(bounds,88);
        originDrawnRef.current = origin;
      };
      void drawRoadRoute();
    };
    drawRouteRef.current = drawRouteNow;

    const addMarker = (marker: any) => {
      if (cancelled) return;
      const markerOptions: any = {
        position: { lat: marker.lat, lng: marker.lng },
        map: mapInstance,
        title: marker.title || "",
      };
      const markerType = String(marker.markerType || "source");
      const markerStyles: Record<string,{color:string;short:string}> = {
        source: {color:"#15803d",short:"S"},
        destination: {color:"#dc2626",short:"D"},
        completed: {color:"#15803d",short:"✓"},
        both: {color:"#7c3aed",short:"S/D"},
        partner: {color:"#2563eb",short:"YOU"},
      };
      const baseStyle = markerStyles[markerType] || markerStyles.source;
      const style = {
        ...baseStyle,
        // Allow callers to distinguish approximate GPS from verified live GPS.
        color: typeof marker.color === "string" && marker.color.trim()
          ? marker.color
          : baseStyle.color,
      };
      const count = String(marker.label || "");
      const escapeSvg = (value: string) => value.replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");
      const badgeWidth = Math.max(22, count.length * 8 + 12);
      const width = 64 + badgeWidth;
      const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="62" viewBox="0 0 ${width} 62">
        <path d="M31 58 C25 47 8 34 8 22 A23 23 0 1 1 54 22 C54 34 37 47 31 58Z" fill="${style.color}" stroke="#ffffff" stroke-width="3"/>
        <rect x="18" y="15" width="26" height="19" rx="2" fill="#ffffff"/>
        <path d="M15 17 L31 7 L47 17" fill="none" stroke="#ffffff" stroke-width="4" stroke-linecap="round" stroke-linejoin="round"/>
        <text x="31" y="29" text-anchor="middle" fill="${style.color}" font-family="Arial,sans-serif" font-size="${style.short.length>1?8:12}" font-weight="900">${style.short}</text>
        <rect x="48" y="0" width="${badgeWidth}" height="22" rx="11" fill="#0f172a" stroke="#ffffff" stroke-width="2"/>
        <text x="${48+badgeWidth/2}" y="15" text-anchor="middle" fill="#ffffff" font-family="Arial,sans-serif" font-size="11" font-weight="800">${escapeSvg(count)}</text>
      </svg>`;
      markerOptions.icon = {
        url: `data:image/svg+xml;charset=UTF-8,${encodeURIComponent(svg)}`,
        scaledSize: new core.Size(width, 62),
        anchor: new core.Point(31, 60),
      };
      const markerInstance = new markerLib.Marker(markerOptions);

      if (marker.hoverInfo || marker.info) {
        const infoWindow = new _maps.InfoWindow({
          // Put the location name and grouped order count in the popup header
          // so useful information starts at the very top of the window.
          headerContent: marker.title || "",
          content: marker.hoverInfo || `<div style="padding: 8px; max-width: 200px;">
            <strong>${marker.title || ""}</strong>
            <p style="margin: 4px 0; font-size: 12px;">${marker.info}</p>
          </div>`,
          maxWidth: 360,
        });

        markerInstance.addListener("mouseover", () => {
          infoWindow.open(mapInstance, markerInstance);
        });
        // Keep the info window open while the pointer moves from the pin
        // into the popup, so users can scroll through every order in the group.
        // The user can dismiss it with the InfoWindow close button or open another pin.
        markerInstance.addListener("click", () => {
          infoWindow.open(mapInstance, markerInstance);
          if (onMarkerClick) onMarkerClick(marker);
        });
      }

      markersRef.current.push(markerInstance);

      // The completed road route controls the viewport. Avoid fitting once per marker,
      // which can leave the map zoomed into the last warehouse cluster.

      if (marker.lat != null && marker.lng != null) {
        const exists = stopsRef.current.some(
          (s) => Math.abs(s.lat - marker.lat) < 1e-4 && Math.abs(s.lng - marker.lng) < 1e-4
        );
        if (!exists) stopsRef.current.push({ lat: marker.lat, lng: marker.lng });
        // With an explicit ordered route, wait until every marker is mounted
        // and draw that single itinerary once below. Per-marker redraws can
        // launch overlapping road requests and leave confusing route segments.
        if (route.length === 0) drawRouteNow();
      }
    };

    markers
      .filter((m) => m.lat != null && m.lng != null)
      .forEach(addMarker);

    // An explicit planned route must render even when there are no marker
    // objects (or while address-only markers are still being geocoded).
    // Fit the viewport to the actual ordered route, not to the driver's GPS.
    const explicitRoutePoints = route.filter((point) =>
      Number.isFinite(Number(point.lat)) && Number.isFinite(Number(point.lng))
    ).map((point) => ({lat:Number(point.lat),lng:Number(point.lng)}));
    if (explicitRoutePoints.length > 1) {
      const bounds = new core.LatLngBounds();
      explicitRoutePoints.forEach((point) => bounds.extend(point));
      // Keep the partner's approximate/verified location in view even when
      // the explicit route itself contains only warehouse stops.
      markers
        .filter((marker:any) => marker.markerType === "partner" &&
          Number.isFinite(Number(marker.lat)) && Number.isFinite(Number(marker.lng)))
        .forEach((marker:any) => bounds.extend({
          lat: Number(marker.lat),
          lng: Number(marker.lng),
        }));
      mapInstance.fitBounds(bounds, 56);
      drawRouteNow();
    }

    const toGeocode = markers.filter(
      (m) => (m.lat == null || m.lng == null) && m.address
    );
    if (toGeocode.length > 0) {
      // Deduplicate by address so identical stops are only geocoded once.
      const grouped = new globalThis.Map<string, any[]>();
      toGeocode.forEach((m) => {
        const key = (m.address || "").trim();
        if (!grouped.has(key)) grouped.set(key, []);
        grouped.get(key)!.push(m);
      });

      const resolvedBounds = new globalThis.google.maps.LatLngBounds();
      let resolvedCount = 0;
      const addResolved = (address: string, lat: number, lng: number) => {
        if (cancelled || !Number.isFinite(lat) || !Number.isFinite(lng)) return;
        (grouped.get(address) || []).forEach((m) => addMarker({ ...m, lat, lng }));
        resolvedBounds.extend({ lat, lng });
        resolvedCount += 1;
        if (resolvedCount === grouped.size) {
          mapInstance.fitBounds(resolvedBounds, 64);
          if (resolvedCount === 1) mapInstance.setZoom(13);
        }
      };

      // Free fallback (no API key / billing required) so delivery stops still
      // appear even when the Google Geocoder is denied (e.g. billing disabled).
      // Nominatim often fails on long Indian addresses, so we retry with
      // progressively shorter suffixes (down to state/country) until it resolves.
      const geocodeWithNominatim = (address: string, items: any[]): void => {
        const parts = (address || "").split(",").map((part) => part.trim()).filter(Boolean);
        // Indian PIN codes can point to a different post-office locality than
        // the customer's actual village/town. Never let a PIN-only or broad
        // district fallback move a delivery stop to a neighbouring town.
        const withoutPin = parts.filter((part) => !/^\d{6}$/.test(part));
        const queries = [
          withoutPin.join(", ") + ", India",
          withoutPin.slice(1).join(", ") + ", India",
          withoutPin.slice(-4).join(", ") + ", India",
          withoutPin.slice(-3).join(", ") + ", India",
        ].filter((query) => query.replace(/, India$/, "").split(",").filter(Boolean).length >= 2);
        const uniqueQueries = Array.from(new Set(queries));
        const attempt = (index: number): void => {
          if (cancelled || index >= uniqueQueries.length) return;
          fetch(
            `https://nominatim.openstreetmap.org/search?format=json&limit=5&countrycodes=in&addressdetails=1&q=${encodeURIComponent(uniqueQueries[index])}`,
            { headers: { "Accept-Language": "en", "User-Agent": "agri-delivery-app/1.0" } }
          )
            .then((response) => response.json())
            .then((data: any[]) => {
              if (cancelled) return;
              const aliases: Record<string,string> = { trichy: "tiruchirappalli", tiruchirapalli: "tiruchirappalli" };
              const tokens = withoutPin.join(" ").toLowerCase().split(/[^a-z0-9]+/).filter((token) => token.length > 2 && !["india", "tamil", "nadu"].includes(token));
              // The first locality in the delivery address is the customer's
              // actual town/village. A district-only match is not a valid stop.
              const primaryLocality = String(withoutPin[0] || "").toLowerCase().replace(/[^a-z0-9]/g, "");
              const primaryAlias = aliases[primaryLocality] || primaryLocality;
              const ranked = (Array.isArray(data) ? data : []).map((item) => {
                const label = String(item.display_name || "").toLowerCase();
                const normalizedLabel = label.replace(/[^a-z0-9]+/g, " ");
                const primaryMatch = primaryLocality.length > 2 && (normalizedLabel.includes(primaryLocality) || normalizedLabel.includes(primaryAlias));
                const score = tokens.reduce((total, token) => {
                  const alias = aliases[token] || token;
                  return total + (normalizedLabel.includes(token) || normalizedLabel.includes(alias) ? 1 : 0);
                }, 0);
                return { item, score, primaryMatch };
              }).filter((candidate) => candidate.primaryMatch).sort((a, b) => b.score - a.score);
              const best = ranked[0];
              // Reject broad district/city matches instead of placing the pin
              // at a plausible but incorrect neighbouring town.
              if (best) {
                const lat = Number(best.item.lat), lng = Number(best.item.lon);
                if (Number.isFinite(lat) && Number.isFinite(lng)) {
                  addResolved(address, lat, lng);
                  return;
                }
              }
              attempt(index + 1);
            })
            .catch(() => attempt(index + 1));
        };
        attempt(0);
      };

      grouped.forEach((items, address) => {
        geocodeWithNominatim(address, items);
      });
    }

    if (markers.length === 0 && route.length === 0) {
      mapInstance.setCenter({ lat: center.lat, lng: center.lng });
      mapInstance.setZoom(zoom);
    }

    return () => {
      cancelled = true;
      // Invalidate in-flight requests from this effect before the next update.
      if (routeRequestIdRef.current === effectRequestId || routeRequestIdRef.current > effectRequestId) {
        routeRequestIdRef.current += 1;
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hasGoogleMapsKey, mapReady, markersKey, routeKey]);

  // Draw each route from the Local Hub to its real customer destinations.
  // Resolve full Indian addresses with progressively shorter search phrases so
  // a missing house-level result does not silently remove the whole route.
  useEffect(() => {
    const mapInstance = mapInstanceRef.current;
    const libs = libsRef.current;
    if (!hasGoogleMapsKey || !mapReady || !mapInstance || !libs) return;
    const { maps } = libs;
    let cancelled = false;
    const activeLines: any[] = [];
    const infoWindow = new maps.InfoWindow();
    const aliases: Record<string,string> = { trichy: "tiruchirappalli", tiruchirapalli: "tiruchirappalli" };
    const geocodeAddress = async (address: string) => {
      const parts = address.split(",").map((part) => part.trim()).filter(Boolean);
      const withoutPin = parts.filter((part) => !/^\d{6}$/.test(part));
      const queries = Array.from(new Set([
        withoutPin.join(", ") + ", India",
        withoutPin.slice(1).join(", ") + ", India",
        withoutPin.slice(-4).join(", ") + ", India",
        withoutPin.slice(-3).join(", ") + ", India",
      ].filter((query) => query.replace(/, India$/, "").split(",").filter(Boolean).length >= 2)));
      const tokens = withoutPin.join(" ").toLowerCase().split(/[^a-z0-9]+/).filter((token) => token.length > 2 && !["india", "tamil", "nadu"].includes(token));
      const primaryLocality = String(withoutPin[0] || "").toLowerCase().replace(/[^a-z0-9]/g, "");
      const primaryAlias = aliases[primaryLocality] || primaryLocality;
      for (const query of queries) {
        try {
          const response = await fetch(
            "https://nominatim.openstreetmap.org/search?format=json&limit=5&countrycodes=in&addressdetails=1&q=" + encodeURIComponent(query),
            {headers:{"Accept-Language":"en","User-Agent":"agri-delivery-app/1.0"}}
          );
          if (!response.ok) continue;
          const data = await response.json();
          const ranked = (Array.isArray(data) ? data : []).map((item: any) => {
            const label = String(item.display_name || "").toLowerCase();
            const normalizedLabel = label.replace(/[^a-z0-9]+/g, " ");
            const primaryMatch = primaryLocality.length > 2 && (normalizedLabel.includes(primaryLocality) || normalizedLabel.includes(primaryAlias));
            const score = tokens.reduce((total, token) => total + (normalizedLabel.includes(token) || normalizedLabel.includes(aliases[token] || token) ? 1 : 0), 0);
            return {item,score,primaryMatch};
          }).filter((candidate: any) => candidate.primaryMatch).sort((a: any,b: any)=>b.score-a.score);
          const best = ranked[0];
          if (best) {
            const lat = Number(best.item.lat), lng = Number(best.item.lon);
            if (Number.isFinite(lat) && Number.isFinite(lng)) return {lat,lng};
          }
        } catch { /* try the next locality-aware query */ }
      }
      return null;
    };
    const resolvePoint = async (point: {lat?:number;lng?:number;address?:string}) => {
      if (Number.isFinite(Number(point.lat)) && Number.isFinite(Number(point.lng))) {
        return {lat:Number(point.lat),lng:Number(point.lng)};
      }
      return point.address ? geocodeAddress(point.address) : null;
    };
    const drawSegment = async (segment: any) => {
      // Resolve in sequence to preserve Local Hub -> stop 1 -> stop 2 order.
      const points: Array<{lat:number;lng:number}> = [];
      for (const point of segment.points || []) {
        if (cancelled) return;
        const resolved = await resolvePoint(point);
        if (resolved && (!points.length ||
          Math.abs(points[points.length - 1].lat - resolved.lat) > 0.00001 ||
          Math.abs(points[points.length - 1].lng - resolved.lng) > 0.00001)) {
          points.push(resolved);
        }
      }
      if (cancelled || points.length < 2) return;
      // Avoid LatLngBounds: some Maps JS loader configurations expose the
      // map classes without the LatLngBounds constructor. Compute a safe
      // viewport centre directly from the resolved route points instead.
      const routeCenter = {
        lat: points.reduce((sum, point) => sum + point.lat, 0) / points.length,
        lng: points.reduce((sum, point) => sum + point.lng, 0) / points.length,
      };
      const coords = points.map((point) => point.lng + "," + point.lat).join(";");
      let path = points;
      try {
        const response = await fetch("https://router.project-osrm.org/route/v1/driving/" + coords + "?overview=full&geometries=geojson&steps=false");
        const data = await response.json();
        const geometry = data?.code === "Ok" ? data?.routes?.[0]?.geometry?.coordinates : null;
        if (Array.isArray(geometry) && geometry.length > 1) {
          path = geometry.map((coordinate:number[]) => ({lat:Number(coordinate[1]),lng:Number(coordinate[0])}));
        }
      } catch { /* show a direct fallback line if road routing is unavailable */ }
      if (cancelled) return;
      const line = new maps.Polyline({
        path,
        geodesic:false,
        strokeColor:segment.color || "#94a3b8",
        strokeWeight:5,
        strokeOpacity:0.95,
        map:mapInstance,
        icons:[{
          icon:{path:maps.SymbolPath?.FORWARD_CLOSED_ARROW || "M 0,-1 1,1 -1,1 z",scale:2.5,strokeColor:"#ffffff",strokeWeight:1,fillColor:segment.color || "#64748b",fillOpacity:1},
          offset:"55%",
          repeat:"150px",
        }],
      });
      line.addListener("mouseover",(event:any)=>{
        infoWindow.setContent("<div style=\"padding:8px;max-width:240px\"><strong>" + (segment.title || "Delivery route") + "</strong><p style=\"margin:4px 0;font-size:12px\">" + (segment.info || "Local Hub to customer deliveries") + "</p></div>");
        infoWindow.setPosition(event.latLng);
        infoWindow.open(mapInstance);
        line.setOptions({strokeWeight:7,strokeOpacity:1});
      });
      line.addListener("mouseout",()=>{infoWindow.close();line.setOptions({strokeWeight:5,strokeOpacity:0.95});});
      line.addListener("click",()=>onRouteClickRef.current?.(segment));
      activeLines.push(line);
      // Ensure the route, not a stale/default map centre, controls the viewport.
      mapInstance.setCenter(routeCenter);
      mapInstance.setZoom(points.length > 2 ? 11 : 12);
    };
    routeSegments.forEach((segment) => { void drawSegment(segment); });
    return () => {
      cancelled = true;
      activeLines.forEach((line)=>line.setMap(null));
      infoWindow.close();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hasGoogleMapsKey, mapReady, routeSegmentsKey]);

  // Draw the selected delivery radius as a translucent circle around the origin
  // (the farm or the farmer's live location). Re-created only when it changes.
  useEffect(() => {
    const mapInstance = mapInstanceRef.current;
    const libs = libsRef.current;
    if (!hasGoogleMapsKey || !mapReady || !mapInstance || !libs) return;
    const { maps } = libs;

    if (radiusCircleRef.current) {
      radiusCircleRef.current.setMap(null);
      radiusCircleRef.current = null;
    }
    if (!circle || circle.center.lat == null || circle.center.lng == null) return;

    const radiusMeters = Math.max(1, Number(circle.radiusKm) || 0) * 1000;
    if (!radiusMeters) return;

    radiusCircleRef.current = new maps.Circle({
      strokeColor: "#6366F1",
      strokeOpacity: 0.85,
      strokeWeight: 2,
      fillColor: "#6366F1",
      fillOpacity: 0.08,
      map: mapInstance,
      center: { lat: circle.center.lat, lng: circle.center.lng },
      radius: radiusMeters,
    });

    return () => {
      if (radiusCircleRef.current) {
        radiusCircleRef.current.setMap(null);
        radiusCircleRef.current = null;
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hasGoogleMapsKey, mapReady, circleKey]);

  // Live tracking: watch the user's position and keep a "you are here" blue dot
  // in sync, panning the map to follow while they deliver.
  useEffect(() => {
    const mapInstance = mapInstanceRef.current;
    const libs = libsRef.current;
    // When the parent supplies its live GPS reading, use that single source
    // of truth instead of allowing this component to overwrite it with a
    // separate browser watcher.
    if (!hasGoogleMapsKey || !mapReady || !trackUserLocation || userLocation || !mapInstance || !libs) return;
    if (!("geolocation" in navigator)) return;

    const { maps: _maps, marker: markerLib, core } = libs;
    let watchId: number | undefined;

    watchId = navigator.geolocation.watchPosition(
      (position) => {
        const pos = { lat: position.coords.latitude, lng: position.coords.longitude };
        userPosRef.current = pos;
        if (!userMarkerRef.current) {
          userMarkerRef.current = new markerLib.Marker({
            position: pos,
            map: mapInstance,
            title: "Your location",
            zIndex: 1000,
            icon: {
              // SymbolPath is not exposed consistently by the modular Maps
              // loader; CIRCLE is enum value 0 in the Maps API.
              path: _maps.SymbolPath?.CIRCLE ?? core.SymbolPath?.CIRCLE ?? 0,
              scale: 9,
              fillColor: "#4285F4",
              fillOpacity: 1,
              strokeColor: "#ffffff",
              strokeWeight: 3,
            },
          });
        } else {
          userMarkerRef.current.setPosition(pos);
        }
        mapInstance.panTo(pos);
        drawRouteRef.current();
      },
      () => {
        return;
      },
      { enableHighAccuracy: true, timeout: 15000, maximumAge: 5000 }
    );

    return () => {
      if (watchId != null) navigator.geolocation.clearWatch(watchId);
      if (userMarkerRef.current) {
        userMarkerRef.current.setMap(null);
        userMarkerRef.current = null;
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hasGoogleMapsKey, mapReady, trackUserLocation, userLocation]);

  // Keep the map route synchronized with the page-level GPS reading. This
  // prevents the map's independent watcher from drawing a route from a stale
  // or different browser location than the navigation button uses.
  useEffect(() => {
    if (!userLocation) return;
    userPosRef.current = userLocation;
    const mapInstance = mapInstanceRef.current;
    const libs = libsRef.current;
    if (!mapInstance || !libs || !mapReady) return;

    const { marker: markerLib, maps: _maps, core } = libs;
    if (!userMarkerRef.current) {
      userMarkerRef.current = new markerLib.Marker({
        position: userLocation,
        map: mapInstance,
        title: "Your current location",
        zIndex: 1000,
        icon: {
          path: _maps.SymbolPath?.CIRCLE ?? core.SymbolPath?.CIRCLE ?? 0,
          scale: 9,
          fillColor: "#4285F4",
          fillOpacity: 1,
          strokeColor: "#ffffff",
          strokeWeight: 3,
        },
      });
    } else {
      userMarkerRef.current.setPosition(userLocation);
    }
    drawRouteRef.current();
  }, [userLocation, mapReady]);

  useEffect(() => {
    if (hasGoogleMapsKey && !mapLoadFailed) return;
    const handleFallbackMessage = (event: MessageEvent) => {
      if (!fallbackFrameRef.current || event.source !== fallbackFrameRef.current.contentWindow) return;
      const data = event.data;
      if (!data || typeof data !== "object") return;
      if (data.type === "agri-map-marker" && data.id != null) {
        onMarkerClick?.(markers.find((m) => String(m.id) === String(data.id)));
      }
      if (data.type === "agri-map-click" && Number.isFinite(Number(data.lat)) && Number.isFinite(Number(data.lng))) {
        onMapClick?.({ lat: Number(data.lat), lng: Number(data.lng) });
      }
      if (data.type === "agri-map-route" && data.id != null) {
        onRouteClick?.(routeSegments.find((segment) => String(segment.id) === String(data.id)));
      }
    };
    window.addEventListener("message", handleFallbackMessage);
    return () => window.removeEventListener("message", handleFallbackMessage);
  }, [hasGoogleMapsKey, mapLoadFailed, markers, routeSegments, onMarkerClick, onRouteClick, onMapClick]);

  if (!hasGoogleMapsKey || mapLoadFailed) {
    const fallbackMarkers = markers.filter((m) => Number.isFinite(Number(m.lat)) && Number.isFinite(Number(m.lng))).map((m) => ({ id: String(m.id), lat: Number(m.lat), lng: Number(m.lng), title: String(m.title || ""), displayLabel: m.displayLabel ? String(m.displayLabel) : "", label: String(m.label || ""), markerType: String(m.markerType || "source"), color: String(m.color || "#15803d"), info: String(m.info || "") }));
    const fallbackUser = userLocation ? { lat: Number(userLocation.lat), lng: Number(userLocation.lng) } : null;
    const fallbackRouteStops = route.filter((p) => Number.isFinite(Number(p.lat)) && Number.isFinite(Number(p.lng))).map((p) => ({ lat: Number(p.lat), lng: Number(p.lng) }));
    // Explicit route props already contain the planned origin and ordered
    // stops; only add live GPS when the caller supplied no route sequence.
    const fallbackRoute = drawRoute && fallbackRouteStops.length === 0 && fallbackUser
      ? [fallbackUser]
      : fallbackRouteStops;
    const fallbackRouteSegments = routeSegments.map((segment) => ({ ...segment, points: (segment.points || []).filter((p) => Number.isFinite(Number(p.lat)) && Number.isFinite(Number(p.lng))).map((p) => ({lat:Number(p.lat),lng:Number(p.lng)})) }));
    const fallbackCenter = { lat: Number(center.lat), lng: Number(center.lng) };
    const fallbackCircle = circle ? { lat: Number(circle.center.lat), lng: Number(circle.center.lng), radiusKm: Number(circle.radiusKm || 0) } : null;
    const leafletDocument = String.raw`<!doctype html>\n<html><head><meta charset=\"utf-8\"/><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"/>\n<link rel=\"stylesheet\" href=\"https://unpkg.com/leaflet@1.9.4/dist/leaflet.css\"/>\n<style>html,body,#map{height:100%;margin:0}body{font-family:Arial,sans-serif}.leaflet-control-attribution{font-size:9px}.pin-wrap{position:relative;width:46px;height:54px}.pin{width:38px;height:38px;border-radius:22px 22px 22px 4px;transform:rotate(-45deg);display:flex;align-items:center;justify-content:center;border:3px solid #fff;box-shadow:0 2px 7px rgba(0,0,0,.45)}.pin span{transform:rotate(45deg);color:#fff;font-weight:900;font-size:11px}.pin-count{position:absolute;right:-3px;top:-2px;min-width:20px;height:20px;padding:0 4px;border-radius:12px;background:#0f172a;border:2px solid #fff;color:#fff;font-size:10px;font-weight:800;display:flex;align-items:center;justify-content:center}</style></head>\n<body><div id=\"map\"></div><script src=\"https://unpkg.com/leaflet@1.9.4/dist/leaflet.js\"><\/script><script>\nconst center=__CENTER__;const markers=__MARKERS__;const route=__ROUTE__;const routeSegments=__ROUTE_SEGMENTS__;const circle=__CIRCLE__;const user=__USER__;\nconst map=L.map('map',{zoomControl:true}).setView([center.lat,center.lng],12);\nL.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',{maxZoom:19,attribution:'&copy; OpenStreetMap contributors'}).addTo(map);\nconst bounds=[];\nfunction addPoint(m){const title=String(m.title||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');const type=String(m.markerType||'source');const styles={source:{color:'#15803d',short:'S',role:'SOURCE WAREHOUSE'},destination:{color:'#dc2626',short:'D',role:'DESTINATION WAREHOUSE'},both:{color:'#7c3aed',short:'S/D',role:'SOURCE + DESTINATION'},partner:{color:'#2563eb',short:'YOU',role:'PARTNER BASE'}};const style=styles[type]||styles.source;const count=String(m.label||'').replace(/</g,'&lt;');const html='<div class="pin-wrap"><div class="pin" style="background:'+style.color+'"><span>'+style.short+'</span></div><div class="pin-count">'+count+'</div></div>';const icon=L.divIcon({className:'',html,iconSize:[48,56],iconAnchor:[22,52],popupAnchor:[0,-48]});const marker=L.marker([m.lat,m.lng],{icon}).addTo(map);marker.bindPopup('<strong>'+title+'</strong><br><b>'+style.role+'</b><br><small>'+String(m.info||'').replace(/</g,'&lt;')+'</small>');marker.on('click',()=>parent.postMessage({type:'agri-map-marker',id:m.id},'*'));bounds.push([m.lat,m.lng]);}markers.forEach(addPoint);\nif(user){L.circleMarker([user.lat,user.lng],{radius:9,color:'#fff',weight:3,fillColor:'#2563eb',fillOpacity:1}).addTo(map).bindTooltip('Your location');bounds.push([user.lat,user.lng]);}\nif(circle&&circle.radiusKm>0){L.circle([circle.lat,circle.lng],{radius:circle.radiusKm*1000,color:'#6366f1',weight:2,fillOpacity:.08}).addTo(map);bounds.push([circle.lat,circle.lng]);}\nfunction drawRoadLine(points,style){if(!Array.isArray(points)||points.length<2)return;const coordinates=points.map(p=>p.lng+','+p.lat).join(';');fetch('https://router.project-osrm.org/route/v1/driving/'+coordinates+'?overview=full&geometries=geojson&steps=false').then(r=>{if(!r.ok)throw new Error('Road routing unavailable');return r.json();}).then(data=>{const geometry=data&&data.code==='Ok'&&data.routes&&data.routes[0]&&data.routes[0].geometry&&data.routes[0].geometry.coordinates;if(Array.isArray(geometry)&&geometry.length>1){const roadPath=geometry.map(c=>[c[1],c[0]]);L.polyline(roadPath,style).addTo(map);}else{L.polyline(points.map(p=>[p.lat,p.lng]),Object.assign({},style,{dashArray:'7 8'})).addTo(map);}}).catch(()=>{L.polyline(points.map(p=>[p.lat,p.lng]),Object.assign({},style,{dashArray:'7 8'})).addTo(map);});}\nif(route.length>1)drawRoadLine(route,{color:'#2563eb',weight:6,opacity:.95});\nrouteSegments.forEach(segment=>{if(Array.isArray(segment.points)&&segment.points.length>1)drawRoadLine(segment.points,{color:segment.color||'#94a3b8',weight:4,opacity:.75,dashArray:'8 6'});});\nif(bounds.length>1)map.fitBounds(bounds,{padding:[30,30]});\nmap.on('click',e=>parent.postMessage({type:'agri-map-click',lat:e.latlng.lat,lng:e.latlng.lng},'*'));\n<\/script></body></html>`

      .replace("__CENTER__", JSON.stringify(fallbackCenter))
      .replace("__MARKERS__", JSON.stringify(fallbackMarkers))
      .replace("__ROUTE__", JSON.stringify(fallbackRoute))
      .replace("__ROUTE_SEGMENTS__", JSON.stringify(fallbackRouteSegments))
      .replace("__CIRCLE__", JSON.stringify(fallbackCircle))
      .replace("__USER__", JSON.stringify(fallbackUser));
    return (
      <div className={`relative overflow-hidden rounded-2xl border border-slate-200 bg-slate-100 ${className}`} style={{ height: typeof height === "number" ? `${height}px` : height }}>
        <iframe ref={fallbackFrameRef} title="Farmer delivery map" srcDoc={leafletDocument} className="h-full w-full border-0" sandbox="allow-scripts allow-same-origin" />
        <div className="pointer-events-none absolute left-3 top-3 rounded-lg bg-white/95 px-3 py-2 shadow-sm">
          <p className="text-xs font-semibold text-slate-800">OpenStreetMap</p><p className="text-[10px] text-slate-500">Interactive delivery map</p>
        </div>
      </div>
    );
  }

  return (
    <div
      ref={mapRef}
      className={`relative w-full ${className}`}
      style={{ height: typeof height === "number" ? `${height}px` : height }}
    />
  );
}

export function MapLoading() {
  return (
    <div className="flex h-[400px] w-full items-center justify-center rounded-lg bg-muted">
      <div className="flex flex-col items-center gap-2">
        <div className="h-8 w-8 animate-spin rounded-full border-4 border-primary border-t-transparent" />
        <p className="text-sm text-muted-foreground">Loading map...</p>
      </div>
    </div>
  );
}

export function MapFallback() {
  return (
    <div className="flex h-[400px] w-full items-center justify-center rounded-lg border-2 border-dashed bg-muted/50">
      <div className="text-center">
        <p className="mb-2 text-4xl">Map</p>
        <p className="font-medium">Map Unavailable</p>
        <p className="text-sm text-muted-foreground">Please configure Google Maps API key</p>
      </div>
    </div>
  );
}
