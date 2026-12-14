// What search engines read: the site's address, the pages the sitemap lists, and the title and
// canonical address of player and team pages. Pages link to each other with their season, and
// robots.ts keeps crawlers off `?season=`, so the sitemap is how a crawler finds an entity's own URL.
import type { Metadata } from "next";
import { playerHref, teamHref } from "./entity-links";
import { FINANCE_TEAMS } from "./finance-teams";
import { HOSTED_DEMO_HIDDEN, analyticalNavItems } from "./nav-model";
import { STATS_TABS, TABBED_PAGES } from "./route-consolidation";
import { franchiseOf, teamNameAt } from "./team-era";
import { queryLookup } from "./workbench-api";

export const SITE_URL = "https://courtlens.calebhabesh.com";

/** Public pages no menu or route tab lists. Account, settings and design pages stay out. */
const UNLISTED_PAGES = ["/stats/glossary", "/research/case-studies", "/data-status", "/privacy", "/terms"];

/** Every page of the site that is not one player's or one team's. */
export function sitePages(): string[] {
  const hrefs = [
    ...analyticalNavItems().map(item => item.href),
    ...STATS_TABS.map(tab => tab.href),
    ...Object.values(TABBED_PAGES).flatMap(page => page.tabs.map(tab => tab.href)),
    ...UNLISTED_PAGES,
  ];
  return [...new Set(hrefs)].filter(href => !HOSTED_DEMO_HIDDEN.has(href));
}

/**
 * The sitemap's paths. Teams are today's franchises: a folded team's page needs the season it
 * played (`/teams/CHS` alone is not found).
 */
export function sitemapPaths(playerIds: readonly string[]): string[] {
  return [...sitePages(), ...FINANCE_TEAMS.map(team => teamHref(team.id)), ...playerIds.map(id => playerHref(id))];
}

/**
 * A player page's title and canonical address. An id no player has is kept out of search (its
 * page says so with a 200); when the lookup itself fails the page keeps the general title.
 */
export async function playerMetadata(id: string): Promise<Metadata> {
  const found = await queryLookup({ query: id, kinds: ["player"], limit: 5, signal: AbortSignal.timeout(3000) }).catch(() => null);
  if (!found) return { title: "Player Profile" };
  const player = found.items.find(item => item.canonical_id === id || item.id === id);
  if (!player) return { title: "Player Profile", robots: { index: false } };
  return {
    title: `${player.display_name} Stats`,
    description: `${player.display_name}: NBA career stats by season, with league ranks.`,
    alternates: { canonical: playerHref(player.canonical_id) },
  };
}

/**
 * A team page's title and canonical address: one URL per franchise, whichever id, tricode or era
 * code the link used. A folded team's keeps its season, and without one its page is not found.
 */
export function teamMetadata(id: string, season?: string): Metadata {
  const name = teamNameAt(id.toUpperCase(), season);
  if (!name) return { title: "Team Profile" };
  const franchise = franchiseOf(id);
  if (!franchise && !season) return { title: "Team Profile", robots: { index: false } };
  return {
    title: `${name} Stats`,
    description: `${name}: NBA team and player stats by season, with league ranks.`,
    alternates: { canonical: teamHref(id, franchise ? undefined : { season }) },
  };
}
