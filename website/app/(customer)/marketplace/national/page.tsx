import { redirect } from "next/navigation";

type SearchParams = Record<string, string | string[] | undefined>;

// Legacy marketplace entry point. Keep old links working while rendering
// every customer product-discovery route through the unified marketplace.
export default async function LegacyMarketplaceRedirect({
  searchParams,
}: {
  searchParams: Promise<SearchParams>;
}) {
  const params = await searchParams;
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (typeof value === "string" && value.trim()) query.set(key, value);
  }
  query.set("scope", "national");
  if ("national" === "state") query.set("view", "state");
  if ("national" === "national") query.set("view", "national");
  query.set("page", "1");
  redirect(`/marketplace?${query.toString()}`);
}
