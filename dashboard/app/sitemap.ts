import type { MetadataRoute } from "next";
import { SITE_URL, sitemapPaths } from "@/lib/seo";
import { getPlayerIds } from "@/lib/workbench-api";

// The image is built without an API, so the list is read per request (the API keeps it cached). A
// failed read fails the request: a crawler retries an error, but would trust a list without players.
export const dynamic = "force-dynamic";

export default async function sitemap(): Promise<MetadataRoute.Sitemap> {
  const { player_ids } = await getPlayerIds();
  return sitemapPaths(player_ids).map(path => ({ url: `${SITE_URL}${path}` }));
}
