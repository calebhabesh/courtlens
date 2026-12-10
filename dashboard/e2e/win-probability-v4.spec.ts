import { readFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import type { LiveRead, LiveSlateData } from "../lib/live";
import type { HeadToHead, WinProbabilityPage, WinProbabilityWhy } from "../lib/win-probability";

// W5: the page's v4 sections. `real` is the API's answer on 2026-11-12 (no game graded yet, the
// frozen do-no-harm check); `graded` is TEST DATA for the populated layout, never shown as real.
const read = <T,>(name: string): T => JSON.parse(readFileSync(`e2e/fixtures/${name}.json`, "utf8"));
const real = read<{ page: WinProbabilityPage }>("win-probability-page").page;
const slate = read<LiveRead<LiveSlateData>>("live-slate-2026-11-12");
const why = read<WinProbabilityWhy>("win-probability-why-401909976");
const evidence = process.env.W5_EVIDENCE_DIR;

const interval = (mean: number, spread: number, games: number) => ({ mean, low: mean - spread, high: mean + spread, games });
const curve = [{ predicted: 0.2, observed: 0.18, share: 0.3 }, { predicted: 0.5, observed: 0.53, share: 0.4 }, { predicted: 0.8, observed: 0.79, share: 0.3 }];
const graded: WinProbabilityPage = {
  ...real,
  head_to_head: {
    ...real.head_to_head!, games: 40,
    record_of_calls: { games: 40, original: 25.5, market_informed: 27, line: { games: 39, right: 26.5 }, toss_ups: 6 },
    current: { games: 40, through: "2026-11-20T03:00Z", v1: { ...interval(9.1, 6, 40), result: "better" }, v2: { ...interval(0.004, 0.01, 40), result: "inconclusive", phases: {} } },
  } as HeadToHead,
  head_to_head_calibration: { games: 40, market_informed: { curve, calibration_error: 0.021 }, original: { curve, calibration_error: 0.024 } },
  worked_example: { ...real.worked_example!, stored: true, why: { ...why, result: { home_score: 110, away_score: 101, calls: null } },
    game: { game_id: why.game_id, date: why.date, home: "PHI", away: "TOR", home_score: 110, away_score: 101, calls: { original: 1, market_informed: 1, line: 1 } } },
};

async function mock(page: Page, body: WinProbabilityPage, liveSlate: LiveRead<LiveSlateData> = slate) {
  await page.route("**/api/win-probability", route => route.fulfill({ json: body }));
  await page.route("**/api/live?**", route => route.fulfill({ json: liveSlate }));
  await page.route("**/api/win-probability/games/*/breakdown**", route => route.fulfill({ json: why }));
}

async function shot(page: Page, name: string) {
  if (!evidence) return;
  await page.evaluate(() => Promise.all(document.getAnimations().map(a => a.finished.catch(() => undefined))));
  await page.waitForTimeout(300);
  await page.screenshot({ path: `${evidence}/${name}.png`, fullPage: true, style: ".courtlens-header, .skip-link { visibility: hidden !important; }" });
}

test("the v4 sections come first, in the plan's order, and read correctly before any graded game", async ({ page }) => {
  await mock(page, real);
  await page.setViewportSize({ width: 1440, height: 1000 });
  // The slate fixture is 2026-11-12's; without a fixed clock the date strip marks the real today.
  await page.clock.setFixedTime(new Date("2026-11-12T17:00:00Z"));
  await page.goto("/research/win-probability");
  // Visible copies only: the fixed browser clock (the 12th) differs from the server's, so React can
  // re-render the page on the client and leave the streamed server copy hidden in the DOM.
  await expect(page.getByText("CourtLens picks a favorite for every game, shows its reasoning, and is graded every night.").filter({ visible: true })).toBeVisible();
  await page.locator("#trial").waitFor();
  const ids = await page.locator(".wp-page > section.rs-section, .wp-page > h2#evidence").evaluateAll(els => els.map(e => e.id));
  expect(ids.slice(0, 6)).toEqual(["slate", "track-record", "how", "trial", "evidence", "answer"]);
  const cards = page.getByRole("list", { name: "Predictions" }).getByRole("link");
  await expect(cards).toHaveCount(4);
  const first = cards.first();
  await expect(first).toHaveAttribute("aria-label", "Toronto Raptors at Philadelphia 76ers, 7:00 PM EST. CourtLens: PHI 56% to win. Open the game and why.");
  // W-D16: the card's chance is the own read; the Market-informed model's is a chip beside the line.
  await expect(first.locator(".wpc-pcts [data-favoured]")).toHaveText("56%");
  await expect(first.locator('[data-field="with-line"]')).toHaveText("With the line: PHI 71%");
  await expect(first.locator(".wpc-call")).toHaveText(/CourtLens\s*favors\s*Philadelphia 76ers/);
  await expect(first.locator(".wpc-line")).toHaveText("Line: PHI by 7.5");
  await expect(first).toHaveAttribute("href", "/live/games/401909976?date=2026-11-12&tab=pregame&from=win-probability");
  // The bar splits at the sealed chance: away 44%, home 56%.
  const [bar, away] = [await first.locator(".wpc-bar").boundingBox(), await first.locator('.wpc-bar [data-side="away"]').boundingBox()];
  expect(away!.width / bar!.width).toBeCloseTo(1 - why.prediction.home_win, 2);
  await expect(page.getByRole("navigation", { name: "Live dates" }).locator('[aria-current="date"]')).toContainText("12");
  await expect(page.locator('[data-field="record-empty"]')).toContainText("No game graded yet");
  await expect(page.locator('[data-field="weight"]')).toContainText("That is the number CourtLens leads with. A second model, on trial, swaps the own read for the betting line (the fit gave the line a weight of 100%)");
  await expect(page.locator('[data-field="example-empty"]')).toContainText("a player ESPN listed Out cost at least 1.0 point");
  // Round 3: the flow diagram draws the first sealed game, its streams adding up to the own read.
  const flow = page.locator('[data-field="flow"]');
  await expect(flow).toHaveAttribute("data-game", "401909976");
  await expect(flow.locator(".wpf-band")).toHaveCount(8);
  // The own read is the margin; the betting line is one dashed second path, its chance under the prediction.
  await expect(flow.locator(".wpf-second")).toHaveCount(1);
  await expect(flow.locator('[data-node="margin"]')).toContainText("PHI by 2.1");
  await expect(flow.locator('[data-node="final"] .wpf-final-pct')).toHaveText("56%");
  await expect(flow.locator('[data-field="flow-with-line"]')).toHaveText("With the line: PHI 71%");
  await expect(flow.locator('[data-node="final"]')).toContainText("Philadelphia 76ers");
  await flow.getByRole("radio", { name: "Own read" }).click();
  await expect(flow.locator('[data-field="own-equation"]')).toContainText("PHI by 2.1");
  await expect(flow.locator('[data-step="own"] .wpf-spec')).toContainText("Why linear");
  await expect(flow.locator('[data-step="own"] .wpf-spec')).toContainText("alone they were worse (13.79 points missed against 13.73)");
  await flow.getByRole("radio", { name: "Betting line" }).click();
  await expect(flow.locator('[data-step="line"] .wpf-lead')).toContainText("CourtLens' prediction does not use the betting line.");
  await expect(flow.locator('[data-field="line-equation"]')).toContainText("PHI 71%");
  await expect(page.locator('[data-field="trial-progress"]')).toContainText("0 of 300 games");
  await expect(page.locator('[data-field="too-early"]')).toContainText("Too early to call");
  await expect(page.locator('[data-field="too-early"]')).toContainText("Running numbers appear from game 25");
  await expect(page.locator('[data-field="serving"]')).toHaveAttribute("data-model", "original");
  await expect(page.locator('[data-field="serving"]')).toHaveAttribute("data-registered", "market_informed");
  await expect(page.locator('[data-field="serving"]')).toContainText("Live leads with CourtLens' own read (the Original model)");
  await expect(page.locator('[data-field="do-no-harm"]')).toContainText("On 2,439 games of 2024-25 and 2025-26");
  await expect(page.locator('[data-field="do-no-harm"]')).toContainText("It passed all three.");
  await page.getByText(/^Protocol notes/).click();
  await expect(page.locator('[data-field="protocol-notes"] li')).toHaveCount(real.protocol_notes!.length);
  await shot(page, "w5-page-1440");
  await page.setViewportSize({ width: 390, height: 844 });
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await shot(page, "w5-page-390");
});

test("offseason: no slate today or earlier says so", async ({ page }) => {
  await mock(page, real, { ...slate, data: { games: [], calendar: [] } });
  await page.goto("/research/win-probability");
  await expect(page.locator('[data-field="slate-empty"]')).toContainText("No games are scheduled");
});

test("a date ESPN has not answered for is not called a day without games", async ({ page }) => {
  await mock(page, real, { ...slate, status: "source_error", error: "espn_paused", data: null, acquired_at: null, age_seconds: null });
  await page.goto("/research/win-probability?day=2026-12-08");
  await expect(page.getByText("ESPN hasn't answered for this date yet.")).toBeVisible();
  await expect(page.locator('[data-field="slate-empty"]')).toHaveCount(0);
  await page.getByText("Why?").first().click();
  await expect(page.getByText(/stopped asking for now and tries again within the hour/)).toBeVisible();
});

test("a day with no games shows the latest earlier slate", async ({ page }) => {
  await page.route("**/api/win-probability", route => route.fulfill({ json: real }));
  await page.route("**/api/live?**", route => {
    const day = new URL(route.request().url()).searchParams.get("slate_date");
    return route.fulfill({ json: day === "2026-11-12" ? slate : { ...slate, data: { games: [], calendar: ["2026-11-10", "2026-11-12", "2099-01-01"] } } });
  });
  await page.clock.setFixedTime(new Date("2026-11-13T17:00:00Z"));
  await page.goto("/research/win-probability");
  await expect(page.getByRole("heading", { name: "Nov 12, 2026" })).toBeVisible();
  await expect(page.locator('[data-field="slate-day"]')).toContainText("No games today.");
  await expect(page.locator('[data-field="slate-day"]')).toHaveAttribute("data-day", "2026-11-12");
});

test("graded games (test data): record, calibration, the worked example and the running read", async ({ page }) => {
  await mock(page, graded);
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto("/research/win-probability");
  await expect(page.locator('[data-field="record"]')).toHaveText("On 40 games since the Market-informed model's freeze, CourtLens' own read picked the winner 25.5 times (64%).");
  await expect(page.locator('[data-field="record-table"] .wp-tile').first()).toContainText("CourtLens' Own Read");
  await expect(page.locator('[data-field="record-table"] .wp-tile[data-tone="serving"]')).toContainText("25.5 of 40");
  await expect(page.locator('[data-field="record-table"]')).toContainText("27 of 40");
  await expect(page.locator('[data-field="record-table"]')).toContainText("25.5 of 40");
  await expect(page.locator('[data-field="record-table"]')).toContainText("26.5 of 39");
  await expect(page.getByRole("figure", { name: "Calibration on the graded games" })).toBeVisible();
  const example = page.locator('[data-field="example"]');
  await expect(example.locator('[data-field="headline"]')).toContainText("CourtLens favors");
  await expect(example.locator('[data-field="result"]')).toContainText("the call was RIGHT");
  await expect(page.locator('[data-field="v1"]')).toContainText("+9.10");
  await expect(page.locator('[data-field="v2"]')).toContainText("no clear difference");
  await expect(page.locator('[data-field="too-early"]')).toContainText("The running numbers below can change");
  await shot(page, "w5-page-graded-test-data-1440");
});

test("the date strip moves the board; a final card says whether the call was right", async ({ page }) => {
  const games = slate.data!.games;
  const finals = { ...slate, data: { ...slate.data!, games: [{ ...games[0], status: "final" as const,
    teams: games[0].teams.map(t => ({ ...t, score: t.side === "home" ? 110 : 101, winner: t.side === "home" })), prediction: { ...games[0].prediction!, right: true } }] } };
  await page.route("**/api/win-probability", route => route.fulfill({ json: real }));
  await page.route("**/api/live?**", route => route.fulfill({ json: new URL(route.request().url()).searchParams.get("slate_date") === "2026-11-11" ? finals : slate }));
  await page.goto("/research/win-probability?day=2026-11-12");
  await page.getByRole("navigation", { name: "Live dates" }).getByRole("link", { name: "Previous day" }).click();
  await expect(page).toHaveURL(/day=2026-11-11/);
  const card = page.getByRole("list", { name: "Predictions" }).getByRole("link").first();
  await expect(card.locator(".wpc-call")).toHaveText(/Called\s*Philadelphia 76ers\s*RIGHT/);
  await expect(card.locator(".wpc-call")).toHaveAttribute("data-right", "true");
  await expect(card.locator('.wpc-team[data-side="home"] .wpc-score')).toHaveText("110");
  await expect(card).toHaveAttribute("href", "/live/games/401909976?date=2026-11-12&tab=pregame&from=win-probability");
  await shot(page, "w5-board-final-test-data-1440");
});
