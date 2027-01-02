import { NextRequest, NextResponse } from "next/server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

type GeoResult = { lat: number; lng: number } | null;

async function searchPhoton(query: string): Promise<GeoResult> {
  const url = new URL("https://photon.komoot.io/api/");
  url.searchParams.set("limit", "1");
  url.searchParams.set("lang", "en");
  url.searchParams.set("q", query);
  const response = await fetch(url.toString(), {
    headers: { "Accept": "application/json", "User-Agent": "AgriConnect/1.0 (farm pickup geocoding)" },
    signal: AbortSignal.timeout(10000),
    next: { revalidate: 86400 },
  });
  if (!response.ok) return null;
  const data = await response.json();
  const coordinates = data?.features?.[0]?.geometry?.coordinates;
  if (!Array.isArray(coordinates) || coordinates.length < 2) return null;
  const lng = Number(coordinates[0]);
  const lat = Number(coordinates[1]);
  if (!Number.isFinite(lat) || !Number.isFinite(lng) || lat < -90 || lat > 90 || lng < -180 || lng > 180) return null;
  return { lat, lng };
}

async function searchNominatim(query: string): Promise<GeoResult> {
  const url = new URL("https://nominatim.openstreetmap.org/search");
  url.searchParams.set("format", "jsonv2");
  url.searchParams.set("limit", "1");
  url.searchParams.set("addressdetails", "1");
  url.searchParams.set("q", query);

  const response = await fetch(url.toString(), {
    headers: {
      "Accept": "application/json",
      "Accept-Language": "en",
      "User-Agent": "AgriConnect/1.0 (farm pickup geocoding)",
    },
    signal: AbortSignal.timeout(10000),
    next: { revalidate: 86400 },
  });
  if (!response.ok) return null;

  const rows = await response.json();
  const first = Array.isArray(rows) ? rows[0] : null;
  if (!first) return null;

  const lat = Number(first.lat);
  const lng = Number(first.lon);
  if (!Number.isFinite(lat) || !Number.isFinite(lng) || lat < -90 || lat > 90 || lng < -180 || lng > 180) {
    return null;
  }
  return { lat, lng };
}

export async function GET(request: NextRequest) {
  const address = (request.nextUrl.searchParams.get("address") || "").trim();
  if (!address) return NextResponse.json({ error: "Address is required" }, { status: 400 });
  if (address.length > 500) return NextResponse.json({ error: "Address is too long" }, { status: 400 });

  const parts = address.split(",").map((part) => part.trim()).filter(Boolean);
  const aliases: Record<string, string> = {
    trichy: "tiruchirappalli",
    tiruchirapalli: "tiruchirappalli",
    manachanallur: "manachanallur",
  };
  const normalize = (value: string) => value.toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
  const primary = normalize(parts[0] || "");
  const primaryAlias = aliases[primary.replace(/\s/g, "")] || primary;
  // Keep the locality at the front of every query. Never accept a district-only
  // fallback for a customer stop because it creates a plausible but wrong pin.
  const candidates = Array.from(new Set([
    parts.join(", "),
    parts.slice(0, 4).join(", "),
    parts.slice(0, 3).join(", "),
    parts.slice(0, 2).join(", "),
  ].filter((candidate) => candidate.split(",").filter(Boolean).length >= 2)));

  try {
    for (const candidate of candidates) {
      const results: Array<{ result: GeoResult; label: string }> = [];
      try {
        const url = new URL("https://nominatim.openstreetmap.org/search");
        url.searchParams.set("format", "jsonv2");
        url.searchParams.set("limit", "8");
        url.searchParams.set("addressdetails", "1");
        url.searchParams.set("countrycodes", "in");
        url.searchParams.set("q", candidate);
        const response = await fetch(url.toString(), {
          headers: { Accept: "application/json", "Accept-Language": "en", "User-Agent": "AgriConnect/1.0 (delivery route geocoding)" },
          signal: AbortSignal.timeout(10000),
          next: { revalidate: 86400 },
        });
        if (response.ok) {
          const rows = await response.json();
          for (const row of Array.isArray(rows) ? rows : []) {
            const a = row?.address || {};
            const locality = [a.village,a.town,a.city,a.municipality,a.suburb,a.neighbourhood,a.hamlet,a.county].filter(Boolean).join(" ");
            const label = normalize([locality,row.display_name].join(" "));
            results.push({ result: { lat: Number(row.lat), lng: Number(row.lon) }, label });
          }
        }
      } catch (error) {
        console.warn("Nominatim delivery geocoding unavailable.", error);
      }
      try {
        const url = new URL("https://photon.komoot.io/api/");
        url.searchParams.set("limit", "8");
        url.searchParams.set("lang", "en");
        url.searchParams.set("q", candidate);
        const response = await fetch(url.toString(), {
          headers: { Accept: "application/json", "User-Agent": "AgriConnect/1.0 (delivery route geocoding)" },
          signal: AbortSignal.timeout(10000),
          next: { revalidate: 86400 },
        });
        if (response.ok) {
          const data = await response.json();
          for (const feature of data?.features || []) {
            const properties = feature?.properties || {};
            const coords = feature?.geometry?.coordinates;
            if (Array.isArray(coords) && coords.length >= 2) {
              results.push({ result: { lat: Number(coords[1]), lng: Number(coords[0]) }, label: normalize([properties.name,properties.city,properties.district,properties.county,properties.state].filter(Boolean).join(" ")) });
            }
          }
        }
      } catch (error) {
        console.warn("Photon delivery geocoding unavailable.", error);
      }
      const matching = results.filter(({result,label}) => {
        if (!result || !Number.isFinite(result.lat) || !Number.isFinite(result.lng) || result.lat < 8 || result.lat > 38 || result.lng < 68 || result.lng > 98) return false;
        if (!primary || primary.length < 3) return false;
        return label.includes(primary) || label.includes(primaryAlias);
      });
      if (matching.length) {
        const chosen = matching[0].result!;
        return NextResponse.json(chosen, { headers: { "Cache-Control": "public, s-maxage=86400, stale-while-revalidate=604800" } });
      }
    }
    return NextResponse.json({ error: "No geocoding result matched the requested locality; location was not guessed" }, { status: 404 });
  } catch (error) {
    console.error("Delivery address geocoding failed:", error);
    return NextResponse.json({ error: "Geocoding service is temporarily unavailable" }, { status: 502 });
  }
}
