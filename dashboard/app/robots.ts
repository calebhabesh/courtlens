import type { MetadataRoute } from "next";
import { SITE_URL } from "@/lib/seo";

/**
 * Pages are open to crawlers; the reads behind Live are not. Each Live date, game or past season a
 * crawler opens is a request from our server to ESPN: on 2026-11-29 one walked Live's dates back to
 * 1956 (about 2,100 ESPN reads in a day) and ESPN's edge refused the server from 2026-12-02. The
 * API's ESPN gate (services/espn_gate.py) bounds what any crawler can cause; this asks the polite
 * ones not to start. Season, day and date variants of a page are the same page for a search index.
 * Most links carry a season, so the sitemap is how crawlers find the player and team pages themselves.
 * Cloudflare puts its managed rules (AI crawlers) ahead of these.
 */
export default function robots(): MetadataRoute.Robots {
  return {
    rules: [{ userAgent: "*", allow: "/", disallow: ["/api/", "/live/", "/*?*season=", "/*?*day=", "/*?*date="] }],
    sitemap: `${SITE_URL}/sitemap.xml`,
  };
}
