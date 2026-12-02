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
  }>;
  route?: Array<{ lat: number; lng: number }>;
  routeSegments?: Array<{ id: string; points: Array<{ lat: number; lng: number }>; color?: string; title?: string; info?: string }>;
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

    const clearRouteLine = () => {
      if (routeLineRef.current) {
        try {
          routeLineRef.current.setMap(null);
        } catch {
          // ignore
        }
        routeLineRef.current = null;
      }
    };

    // Clear existing markers, directions and the auto-route.
    markersRef.current.forEach((m) => m.setMap(null));
    markersRef.current = [];
    if (rendererRef.current) {
      rendererRef.current.setMap(null);
      rendererRef.current = null;
    }
    clearRouteLine();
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
      const stops = route.length > 0 ? route.filter((point) => Number.isFinite(point.lat) && Number.isFinite(point.lng)) : markerStops;
      if (stops.length === 0) return;
      const user = userPosRef.current;

      // A delivery marker is a destination, never a route origin. Wait for
      // the browser GPS fix when this map is tracking the driver's location.
      if (trackUserLocation && !user) return;

      // Throttle: don't re-request unless the origin moved materially.
      if (user && originDrawnRef.current && routeLineRef.current) {
        const prev = originDrawnRef.current;
        const moved = Math.abs(prev.lat - user.lat) + Math.abs(prev.lng - user.lng);
        if (moved < 0.0005) return;
      }

      clearRouteLine();
      const remainingStops = route.length >= 2 ? stops : markerStops;
      const points = user ? [user, ...remainingStops] : remainingStops;
      const origin = { lat: points[0].lat, lng: points[0].lng };
      const destination = { lat: points[points.length - 1].lat, lng: points[points.length - 1].lng };
      const waypoints = points.slice(1, -1).map((p) => ({
        location: { lat: p.lat, lng: p.lng },
        stopover: true,
      }));

      const drawStraight = () => {
        if (points.length < 2) return;
        if (routeLineRef.current) return;
        const line = new _maps.Polyline({
          path: points,
          geodesic: true,
          strokeColor: "#2563EB",
          strokeWeight: 5,
          strokeOpacity: 0.9,
          icons: [{
            icon: {
              path: _maps.SymbolPath?.FORWARD_CLOSED_ARROW ?? "M 0,-1 1,1 -1,1 z",
              scale: 3,
              strokeColor: "#ffffff",
              strokeWeight: 1,
              fillColor: "#1D4ED8",
              fillOpacity: 1,
            },
            offset: "50%",
            repeat: "120px",
          }],
          map: inst,
        });
        routeLineRef.current = line;
        originDrawnRef.current = user || origin;
      };

      const drawOsrmFallback = () => {
        const coords = points.map((p) => `${p.lng},${p.lat}`).join(";");
        fetch(`https://router.project-osrm.org/route/v1/driving/${coords}?overview=full&geometries=geojson`)
          .then((r) => r.json())
          .then((data) => {
            if (cancelled) return;
            const geom = data?.routes?.[0]?.geometry?.coordinates;
            if (!geom || geom.length === 0) {
              drawStraight();
              return;
            }
            const path = geom.map((c: number[]) => ({ lat: c[1], lng: c[0] }));
            const line = new _maps.Polyline({
              path,
              geodesic: true,
              strokeColor: "#2563EB",
              strokeWeight: 5,
              strokeOpacity: 0.9,
              map: inst,
            });
            routeLineRef.current = line;
            originDrawnRef.current = user || origin;
          })
          .catch(() => drawStraight());
      };

      // Use the key-free OSRM route directly. Google Directions can return
      // REQUEST_DENIED when billing or the Directions API is not enabled, and
      // it logs that failure before its callback reaches our fallback.
      drawOsrmFallback();
    };
    drawRouteRef.current = drawRouteNow;

    const addMarker = (marker: any) => {
      if (cancelled) return;
      const markerOptions: any = {
        position: { lat: marker.lat, lng: marker.lng },
        map: mapInstance,
        title: marker.title || "",
      };
      if (marker.displayLabel) {
        // Transparent grouped-location label: no white card behind the order count.
        const label = String(marker.displayLabel).replace(/\\s+/g, " ").trim();
        const escapeSvg = (value: string) =>
          value.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/\"/g, "&quot;");
        const markerParts = label.split(" · ");
        const stopNumber = markerParts.shift() || label;
        const orderCount = markerParts.join(" · ");
        const width = Math.min(190, Math.max(92, Math.max(stopNumber.length * 9, orderCount.length * 6.5) + 24));
        const height = 62;
        const textX = width / 2;
        const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}">
          <text x="${textX}" y="15" text-anchor="middle" fill="#047857" stroke="#ffffff" stroke-width="4" paint-order="stroke" stroke-linejoin="round" font-family="Arial,sans-serif" font-size="13" font-weight="800">${escapeSvg(stopNumber)}</text>
          ${orderCount ? `<text x="${textX}" y="29" text-anchor="middle" fill="#0f172a" stroke="#ffffff" stroke-width="4" paint-order="stroke" stroke-linejoin="round" font-family="Arial,sans-serif" font-size="11" font-weight="700">${escapeSvg(orderCount)}</text>` : ""}
          <text x="${textX}" y="57" text-anchor="middle" font-family="Arial,sans-serif" font-size="25">📍</text>
        </svg>`;
        markerOptions.icon = {
          url: `data:image/svg+xml;charset=UTF-8,${encodeURIComponent(svg)}`,
          scaledSize: new core.Size(width, height),
          anchor: new core.Point(width / 2, height),
        };
      } else if (marker.color || marker.label) {
        // Use a high-contrast, opaque badge for stop numbers. PinElement glyphs
        // can appear as white text directly over map tiles on some Maps builds.
        const label = String(marker.label || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
        const width = Math.max(34, Math.min(116, label.length * 9 + 20));
        const height = 38;
        const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}">
          <rect x="2" y="2" width="${width - 4}" height="34" rx="17" fill="#047857" stroke="#ffffff" stroke-width="3"/>
          <text x="${width / 2}" y="24" text-anchor="middle" fill="#ffffff" stroke="#064e3b" stroke-width="1.2" paint-order="stroke" font-family="Arial,sans-serif" font-size="14" font-weight="700">${label}</text>
        </svg>`;
        markerOptions.icon = {
          url: `data:image/svg+xml;charset=UTF-8,${encodeURIComponent(svg)}`,
          scaledSize: new core.Size(width, height),
          anchor: new core.Point(width / 2, height / 2),
        };
      } else if (marker.icon) {
        markerOptions.icon = {
          url: marker.icon,
          scaledSize: new core.Size(40, 40),
        };
      }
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

      if (markersRef.current.length > 1) {
        // With the modular Maps API, LatLngBounds is exported by the
        // `core` library rather than the `maps` library.
        const bounds = new core.LatLngBounds();
        markersRef.current.forEach((m) => {
          const pos = m.getPosition();
          if (pos) bounds.extend(pos);
        });
        mapInstance.fitBounds(bounds);
      }

      if (marker.lat != null && marker.lng != null) {
        const exists = stopsRef.current.some(
          (s) => Math.abs(s.lat - marker.lat) < 1e-4 && Math.abs(s.lng - marker.lng) < 1e-4
        );
        if (!exists) stopsRef.current.push({ lat: marker.lat, lng: marker.lng });
        drawRouteNow();
      }
    };

    markers
      .filter((m) => m.lat != null && m.lng != null)
      .forEach(addMarker);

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

      const addResolved = (address: string, lat: number, lng: number) => {
        if (cancelled) return;
        (grouped.get(address) || []).forEach((m) => addMarker({ ...m, lat, lng }));
      };

      // Free fallback (no API key / billing required) so delivery stops still
      // appear even when the Google Geocoder is denied (e.g. billing disabled).
      // Nominatim often fails on long Indian addresses, so we retry with
      // progressively shorter suffixes (down to state/country) until it resolves.
      const geocodeWithNominatim = (address: string, items: any[]): void => {
        const parts = (address || "")
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean);
        const suffixes: string[] = [];
        for (let i = 0; i < parts.length; i++) {
          suffixes.push(parts.slice(i).join(", "));
        }
        if (!suffixes.includes(address.trim())) suffixes.unshift(address.trim());

        const attempt = (i: number): void => {
          if (cancelled || i >= suffixes.length) return;
          fetch(
            `https://nominatim.openstreetmap.org/search?format=json&limit=1&q=${encodeURIComponent(suffixes[i])}`,
            { headers: { "Accept-Language": "en", "User-Agent": "agri-delivery-app/1.0" } }
          )
            .then((r) => r.json())
            .then((data: any[]) => {
              if (cancelled) return;
              if (data && data[0]) {
                addResolved(address, parseFloat(data[0].lat), parseFloat(data[0].lon));
              } else {
                attempt(i + 1);
              }
            })
            .catch(() => attempt(i + 1));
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
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hasGoogleMapsKey, mapReady, markersKey, routeKey]);

  // Draw every warehouse-to-warehouse connection independently. The selected
  // route is also rendered by the primary route prop; the other routes remain
  // visible as muted overlays and expose route details on hover/click.
  useEffect(() => {
    const mapInstance = mapInstanceRef.current;
    const libs = libsRef.current;
    if (!hasGoogleMapsKey || !mapReady || !mapInstance || !libs) return;
    const { maps } = libs;
    routeSegmentsRef.current.forEach((line) => line.setMap(null));
    routeSegmentsRef.current = [];
    const infoWindow = new maps.InfoWindow();
    routeSegments.forEach((segment) => {
      const points = (segment.points || []).filter((point) =>
        Number.isFinite(Number(point.lat)) && Number.isFinite(Number(point.lng))
      );
      if (points.length < 2) return;
      const drawSegment = (path: Array<{lat:number;lng:number}>) => {
        if (cancelled || path.length < 2) return;
        const line = new maps.Polyline({
          path,
          geodesic: true,
          strokeColor: segment.color || "#94a3b8",
          strokeWeight: 4,
          strokeOpacity: 0.82,
          map: mapInstance,
          icons: [{
            icon: { path: maps.SymbolPath?.FORWARD_CLOSED_ARROW || "M 0,-1 1,1 -1,1 z", scale: 2.5, strokeColor: "#ffffff", strokeWeight: 1, fillColor: segment.color || "#64748b", fillOpacity: 1 },
            offset: "55%",
            repeat: "150px",
          }],
        });
        line.addListener("mouseover", (event: any) => {
          infoWindow.setContent(
            `<div style="padding:8px;max-width:240px"><strong>${segment.title || "Warehouse route"}</strong><p style="margin:4px 0;font-size:12px">${segment.info || "Select this route to view its orders and operations."}</p></div>`
          );
          infoWindow.setPosition(event.latLng);
          infoWindow.open(mapInstance);
          line.setOptions({strokeWeight:7,strokeOpacity:1});
        });
        line.addListener("mouseout", () => { infoWindow.close(); line.setOptions({strokeWeight:4,strokeOpacity:0.82}); });
        line.addListener("click", () => onRouteClickRef.current?.(segment));
        routeSegmentsRef.current.push(line);
      };
      const coords = points.map((point) => `${point.lng},${point.lat}`).join(";");
      fetch(`https://router.project-osrm.org/route/v1/driving/${coords}?overview=full&geometries=geojson`)
        .then((response) => response.json())
        .then((data) => {
          if (cancelled) return;
          const coordinates = data?.routes?.[0]?.geometry?.coordinates;
          if (Array.isArray(coordinates) && coordinates.length > 1) {
            drawSegment(coordinates.map((coordinate: number[]) => ({lat:coordinate[1],lng:coordinate[0]})));
          } else {
            drawSegment(points);
          }
        })
        .catch(() => drawSegment(points));
    });
    return () => {
      routeSegmentsRef.current.forEach((line) => line.setMap(null));
      routeSegmentsRef.current = [];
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
    const fallbackMarkers = markers.filter((m) => Number.isFinite(Number(m.lat)) && Number.isFinite(Number(m.lng))).map((m) => ({ id: String(m.id), lat: Number(m.lat), lng: Number(m.lng), title: String(m.title || ""), displayLabel: m.displayLabel ? String(m.displayLabel) : "", label: String(m.label || ""), color: String(m.color || "#10B981"), info: String(m.info || "") }));
    const fallbackRoute = route.filter((p) => Number.isFinite(Number(p.lat)) && Number.isFinite(Number(p.lng))).map((p) => ({ lat: Number(p.lat), lng: Number(p.lng) }));
    const fallbackRouteSegments = routeSegments.map((segment) => ({ ...segment, points: (segment.points || []).filter((p) => Number.isFinite(Number(p.lat)) && Number.isFinite(Number(p.lng))).map((p) => ({lat:Number(p.lat),lng:Number(p.lng)})) }));
    const fallbackCenter = { lat: Number(center.lat), lng: Number(center.lng) };
    const fallbackCircle = circle ? { lat: Number(circle.center.lat), lng: Number(circle.center.lng), radiusKm: Number(circle.radiusKm || 0) } : null;
    const fallbackUser = userLocation ? { lat: Number(userLocation.lat), lng: Number(userLocation.lng) } : null;
    const leafletDocument = String.raw`<!doctype html>\n<html><head><meta charset=\"utf-8\"/><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"/>\n<link rel=\"stylesheet\" href=\"https://unpkg.com/leaflet@1.9.4/dist/leaflet.css\"/>\n<style>html,body,#map{height:100%;margin:0}body{font-family:Arial,sans-serif}.leaflet-control-attribution{font-size:9px}.pin{min-width:34px;height:34px;padding:0 8px;border-radius:18px;display:flex;align-items:center;justify-content:center;border:3px solid #fff;background:#047857;box-shadow:0 2px 7px rgba(0,0,0,.55)}.pin span{color:#fff;font-weight:800;font-size:13px;text-shadow:0 1px 2px #064e3b}</style></head>\n<body><div id=\"map\"></div><script src=\"https://unpkg.com/leaflet@1.9.4/dist/leaflet.js\"><\/script><script>\nconst center=__CENTER__;const markers=__MARKERS__;const route=__ROUTE__;const routeSegments=__ROUTE_SEGMENTS__;const circle=__CIRCLE__;const user=__USER__;\nconst map=L.map('map',{zoomControl:true}).setView([center.lat,center.lng],12);\nL.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',{maxZoom:19,attribution:'&copy; OpenStreetMap contributors'}).addTo(map);\nconst bounds=[];\nfunction addPoint(m){const text=String(m.displayLabel||m.title||'').replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');const pinColor=m.color||'#2563EB';const parts=String(text).split(' · ');const line1=parts.shift()||String(text);const line2=parts.join(' · ');const short1=line1.length>28?line1.slice(0,26)+'…':line1;const short2=line2.length>32?line2.slice(0,30)+'…':line2;const html=m.displayLabel?'<div style="display:flex;flex-direction:column;align-items:center;transform:translateY(-2px);white-space:nowrap;text-align:center;text-shadow:-2px -2px 0 #fff,2px -2px 0 #fff,-2px 2px 0 #fff,2px 2px 0 #fff,0 2px 5px rgba(255,255,255,.95)"><div style="font:800 13px Arial,sans-serif;line-height:15px;color:#047857">'+short1+'</div>'+(line2?'<div style="font:700 11px Arial,sans-serif;line-height:14px;color:#0f172a">'+short2+'</div>':'')+'<div style="font-size:25px;line-height:30px;margin-top:1px">📍</div></div>':'<div class="pin" style="background:'+pinColor+'"><span>'+String(m.label||'').replace(/</g,'&lt;')+'</span></div>';const icon=L.divIcon({className:'',html,iconSize:m.displayLabel?[190,62]:[Math.max(34,String(m.label||'').length*9+20),34],iconAnchor:m.displayLabel?[95,61]:[Math.max(17,(String(m.label||'').length*9+20)/2),17],popupAnchor:[0,-40]});const marker=L.marker([m.lat,m.lng],{icon}).addTo(map);marker.bindPopup('<strong>'+m.title.replace(/</g,'&lt;')+'</strong><br><small>'+m.info.replace(/</g,'&lt;')+'</small>');marker.on('click',()=>parent.postMessage({type:'agri-map-marker',id:m.id},'*'));bounds.push([m.lat,m.lng]);}markers.forEach(addPoint);\nif(user){L.circleMarker([user.lat,user.lng],{radius:9,color:'#fff',weight:3,fillColor:'#2563eb',fillOpacity:1}).addTo(map).bindTooltip('Your location');bounds.push([user.lat,user.lng]);}\nif(circle&&circle.radiusKm>0){L.circle([circle.lat,circle.lng],{radius:circle.radiusKm*1000,color:'#6366f1',weight:2,fillOpacity:.08}).addTo(map);bounds.push([circle.lat,circle.lng]);}\nif(route.length>1){const line=L.polyline(route.map(p=>[p.lat,p.lng]),{color:'#2563eb',weight:5}).addTo(map);const pts=line.getLatLngs();for(let i=0;i<pts.length-1;i++){const a=pts[i],b=pts[i+1];const mid=L.latLng((a.lat+b.lat)/2,(a.lng+b.lng)/2);const angle=Math.atan2(b.lng-a.lng,b.lat-a.lat)*180/Math.PI;const arrow=L.divIcon({className:'route-direction-arrow',html:'<div style="transform:rotate('+angle+'deg);color:#1d4ed8;font-size:22px;font-weight:900;text-shadow:-1px -1px #fff,1px 1px #fff">➤</div>',iconSize:[22,22],iconAnchor:[11,11]});L.marker(mid,{icon:arrow,interactive:false}).addTo(map);}}\nif(bounds.length>1)map.fitBounds(bounds,{padding:[30,30]});\nmap.on('click',e=>parent.postMessage({type:'agri-map-click',lat:e.latlng.lat,lng:e.latlng.lng},'*'));\n<\/script></body></html>`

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
