import { test, expect, type APIRequestContext } from "@playwright/test";

// What a crawler reads from the served HTML: one address and one title per page, and a sitemap of
// pages robots.txt lets it open.
const SITE = "https://courtlens.calebhabesh.com";
const GOOGLEBOT = "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)";

async function read(request: APIRequestContext, path: string) {
  const response = await request.get(path, { headers: { "User-Agent": GOOGLEBOT } });
  expect(response.status(), path).toBe(200);
  const head = (await response.text()).split("</head>")[0];
  return {
    canonical: [...head.matchAll(/<link rel="canonical" href="([^"]*)"/g)].map(match => match[1]),
    title: head.match(/<title>([^<]*)<\/title>/)?.[1],
  };
}

test("a page's address is its path, whatever the query", async ({ request }) => {
  for (const path of ["/stats", "/stats?season=2023-24&sort=ast", "/compare?playerA=23&playerB=24", "/research/zts?tab=defense"]) {
    expect((await read(request, path)).canonical, path).toEqual([`${SITE}${path.split("?")[0]}`]);
  }
});

test("a player page is titled with the player and points at his one address", async ({ request }) => {
  for (const path of ["/players/202695", "/players/202695?season=2023-24&releaseId=old&from=stats"]) {
    expect(await read(request, path), path).toEqual({ canonical: [`${SITE}/players/202695`], title: "Kawhi Leonard Stats · CourtLens" });
  }
});

test("a team page has one address for its id and tricode", async ({ request }) => {
  for (const path of ["/teams/1610612761", "/teams/TOR", "/teams/TOR?season=2023-24"]) {
    expect(await read(request, path), path).toEqual({ canonical: [`${SITE}/teams/1610612761`], title: "Toronto Raptors Stats · CourtLens" });
  }
});

test("the sitemap lists players, teams and pages, and robots.txt names it", async ({ request }) => {
  const xml = await (await request.get("/sitemap.xml")).text();
  const urls = [...xml.matchAll(/<loc>([^<]*)<\/loc>/g)].map(match => match[1]);
  expect(urls).toEqual(expect.arrayContaining([`${SITE}/stats`, `${SITE}/teams/1610612761`, `${SITE}/players/202695`]));
  expect(new Set(urls).size).toBe(urls.length);
  expect(await (await request.get("/robots.txt")).text()).toContain(`Sitemap: ${SITE}/sitemap.xml`);
});

test("no two listed pages share a title, and none repeats the site's name", async ({ request }) => {
  const xml = await (await request.get("/sitemap.xml")).text();
  const seen = new Map<string, string>();
  const wrong: string[] = [];
  for (const [, url] of xml.matchAll(/<loc>([^<]*)<\/loc>/g)) {
    const path = url.slice(SITE.length);
    const { title, canonical } = await read(request, path);
    if (canonical.join() !== url) wrong.push(`${path}: canonical ${canonical}`);
    if (title?.match(/CourtLens/g)?.length !== 1) wrong.push(`${path}: title "${title}"`);
    if (seen.has(title!)) wrong.push(`${path}: shares "${title}" with ${seen.get(title!)}`);
    seen.set(title!, path);
  }
  expect(wrong).toEqual([]);
});
