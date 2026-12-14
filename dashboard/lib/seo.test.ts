import { statSync } from "node:fs";
import path from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import robots from "@/app/robots";
import sitemap from "@/app/sitemap";
import { SITE_URL, playerMetadata, sitePages, sitemapPaths, teamMetadata } from "./seo";

const answer = (body: unknown, status = 200) => vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(body), { status })));
const player = (id: string, name: string, canonical = id) => ({ id, canonical_id: canonical, kind: "player", display_name: name });

afterEach(() => vi.unstubAllGlobals());

/** The robots.txt rules, matched as crawlers match them: a prefix, with `*` for anything. */
function blocked(url: string): boolean {
  const rules = [robots().rules].flat().flatMap(rule => rule.disallow ?? []);
  return rules.some(rule => new RegExp(`^${rule.split("*").map(part => part.replace(/[.?+^$()[\]{}|\\]/g, "\\$&")).join(".*")}`).test(url));
}

describe("sitemap", () => {
  it("lists pages that exist, each once", () => {
    const pages = sitePages();
    expect(new Set(pages).size).toBe(pages.length);
    for (const href of pages) expect(statSync(path.resolve(__dirname, "../app", `.${href}`, "page.tsx")).isFile(), href).toBe(true);
  });

  it("lists nothing robots.txt blocks, and no query", () => {
    expect(blocked("/players/2544?season=2026-27")).toBe(true);
    for (const href of sitemapPaths(["2544"])) {
      expect(blocked(href), href).toBe(false);
      expect(href).not.toContain("?");
    }
  });

  it("gives every team and player its own address", async () => {
    answer({ release_id: "r", player_ids: ["2544", "78049"] });
    const urls = (await sitemap()).map(entry => entry.url);
    expect(urls).toContain(`${SITE_URL}/players/2544`);
    expect(urls).toContain(`${SITE_URL}/players/78049`);
    expect(urls.filter(url => url.startsWith(`${SITE_URL}/teams/`))).toHaveLength(30);
    expect(robots().sitemap).toBe(`${SITE_URL}/sitemap.xml`);
  });

  it("fails rather than list a site without players", async () => {
    answer({ detail: "unavailable" }, 503);
    await expect(sitemap()).rejects.toThrow();
  });
});

describe("player metadata", () => {
  it("names the player whose id it is, not one whose id starts the same", async () => {
    answer({ items: [player("202335", "Patrick Patterson"), player("2", "Byron Scott")] });
    expect(await playerMetadata("2")).toMatchObject({ title: "Byron Scott Stats", alternates: { canonical: "/players/2" } });
  });

  it("sends a duplicate identity to the player's own page", async () => {
    answer({ items: [player("203999-copy", "Nikola Jokic", "203999")] });
    expect((await playerMetadata("203999-copy")).alternates).toEqual({ canonical: "/players/203999" });
  });

  it("keeps an unknown id out of search, but not a player the lookup could not answer for", async () => {
    answer({ items: [] });
    expect(await playerMetadata("999")).toEqual({ title: "Player Profile", robots: { index: false } });
    answer({ detail: "unavailable" }, 503);
    expect(await playerMetadata("2544")).toEqual({ title: "Player Profile" });
  });
});

describe("team metadata", () => {
  it("gives a franchise one address, named as it was in the season", () => {
    for (const id of ["1610612760", "OKC", "okc"]) {
      expect(teamMetadata(id)).toMatchObject({ title: "Oklahoma City Thunder Stats", alternates: { canonical: "/teams/1610612760" } });
    }
    expect(teamMetadata("1610612760", "2005-06")).toMatchObject({ title: "Seattle SuperSonics Stats", alternates: { canonical: "/teams/1610612760" } });
  });

  it("keeps a folded team's season, without which its page is not found", () => {
    expect(teamMetadata("CHS", "1948-49")).toMatchObject({ title: "Chicago Stags Stats", alternates: { canonical: "/teams/CHS?season=1948-49" } });
    expect(teamMetadata("CHS").robots).toEqual({ index: false });
  });
});
