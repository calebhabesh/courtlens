import { afterEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";
import * as route from "../app/api/live/[[...path]]/route";
import { formatRecord, gameStatus, lineFavourite, madeAttempted, nearestGameDate, periodLabel, predictionCall, seasonOf, shiftSlate, shootingTone, sourceErrorText, trueShooting, twoPoint, validSlate, type LiveGame, type LiveTeam } from "./live";

const context = (path: string[] = []) => ({ params: Promise.resolve({ path }) });
const request = (path: string) => new NextRequest(`http://localhost:3000/api/live${path}`);
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

describe("Live proxy", () => {
  it("is read-only: GET only, fixed routes and query keys", async () => {
    expect(Object.keys(route).sort()).toEqual(["GET"]);
    const fetch = vi.fn().mockImplementation(async () => Response.json({ data: null })); vi.stubGlobal("fetch", fetch);
    expect((await route.GET(request("/jobs"), context(["jobs"]))).status).toBe(404);
    expect((await route.GET(request("/subscriptions"), context(["subscriptions"]))).status).toBe(404);
    const read = await route.GET(request("?slate_date=2026-10-03&target=http://other.test"), context());
    expect(read.headers.get("cache-control")).toBe("no-store");
    expect(fetch.mock.calls[0][0].pathname).toBe("/api/live");
    expect(fetch.mock.calls[0][0].search).toBe("?slate_date=2026-10-03");
    await route.GET(request("/games/401909869?slate_date=2026-10-26"), context(["games", "401909869"]));
    expect(fetch.mock.calls[1][0].pathname).toBe("/api/live/games/401909869");
    // Standings (row 23) pass through with their season and nothing else.
    expect((await route.GET(request("/standings?season=2026-27&slate_date=2026-10-26"), context(["standings"]))).status).toBe(200);
    expect(fetch.mock.calls[2][0].pathname).toBe("/api/live/standings");
    expect(fetch.mock.calls[2][0].search).toBe("?season=2026-27");
  });
  it("passes status codes without upstream bodies and fails closed on network errors", async () => {
    const fetch = vi.fn().mockResolvedValue(Response.json({ detail: "private upstream payload" }, { status: 422 })); vi.stubGlobal("fetch", fetch);
    const response = await route.GET(request("?slate_date=2026-10-03"), context());
    expect(response.status).toBe(422); expect(await response.text()).not.toContain("private");
    fetch.mockRejectedValue(new Error("secret"));
    expect((await route.GET(request("?slate_date=2026-10-03"), context())).status).toBe(502);
  });
});

const game = (over: Partial<LiveGame>): LiveGame => ({ source_id: "1", canonical_id: null, identity_status: "unmapped", slate_date: "2026-10-26", event_time: "2026-10-26T23:00:00Z", status: "scheduled", period: null, clock: null, teams: [], ...over });

describe("Live source errors", () => {
  it("say in words what ESPN answered, or why CourtLens did not ask", () => {
    expect(sourceErrorText("espn_paused")).toMatch(/^ESPN refused CourtLens' recent requests, so CourtLens has stopped asking/);
    expect(sourceErrorText("espn_budget")).toMatch(/new reads wait for the next hour$/);
    expect(sourceErrorText("http_403")).toBe("ESPN refused CourtLens' request (HTTP 403)");
    expect(sourceErrorText("http_429")).toBe("ESPN refused CourtLens' request (HTTP 429)");
    expect(sourceErrorText("http_503")).toBe("ESPN answered with an error (HTTP 503)");
    expect(sourceErrorText("ReadTimeout")).toBe("ESPN could not be reached (ReadTimeout)");
  });
});

describe("Live formatting", () => {
  it("labels status as the reference site does", () => {
    expect(gameStatus(game({ status: "scheduled" }))).toBe("7:00 PM EDT");
    expect(gameStatus(game({ status: "in_progress", period: 3, clock: "4:21" }))).toBe("Q3 4:21");
    expect(gameStatus(game({ status: "in_progress", period: 5, clock: "1:02" }))).toBe("OT1 1:02");
    expect(gameStatus(game({ status: "in_progress", period: 2, clock: "0.0", status_detail: "Halftime" }))).toBe("Halftime");
    expect(gameStatus(game({ status: "final", status_detail: "Final" }))).toBe("Final");
    expect(gameStatus(game({ status: "final", status_detail: "Final/OT" }))).toBe("Final/OT");
    expect(gameStatus(game({ status: "postponed" }))).toBe("Postponed");
    expect(periodLabel(4)).toBe("Q4"); expect(periodLabel(6)).toBe("OT2");
  });
  it("computes TS% and 2P from the box, unknown without attempts", () => {
    const edwards = { points: "47", "fieldGoalsMade-fieldGoalsAttempted": "19-33", "threePointFieldGoalsMade-threePointFieldGoalsAttempted": "5-15", "freeThrowsMade-freeThrowsAttempted": "4-6" };
    expect(trueShooting(edwards)!.toFixed(1)).toBe("65.9");
    expect(twoPoint(edwards)).toBe("14/18");
    expect(trueShooting({ points: "0", "fieldGoalsMade-fieldGoalsAttempted": "0-0", "freeThrowsMade-freeThrowsAttempted": "0-0" })).toBeNull();
    expect(trueShooting({ points: null })).toBeNull();
    expect(madeAttempted("--")).toBeNull();
    expect([shootingTone(65.9), shootingTone(56.8), shootingTone(50.6), shootingTone(null)]).toEqual(["high", undefined, "low", undefined]);
  });
  it("lands an empty day on the latest earlier game date, else the next", () => {
    const calendar = ["2026-10-20", "2026-10-22", "2026-10-25"];
    expect(nearestGameDate(calendar, "2026-10-24")).toBe("2026-10-22");
    expect(nearestGameDate(calendar, "2026-10-01")).toBe("2026-10-20");
    expect(nearestGameDate(null, "2026-10-24")).toBeNull();
  });
  it("dates and seasons", () => {
    expect(validSlate("2026-02-30")).toBe(false); expect(validSlate("2026-10-26")).toBe(true);
    expect(shiftSlate("2026-10-31", 1)).toBe("2026-11-01");
    expect(seasonOf("2026-10-26")).toBe("2026-27"); expect(seasonOf("2027-04-10")).toBe("2026-27");
  });
});

describe("line favourite (follow-up 8)", () => {
  const team = (tricode: string, side: "home" | "away"): LiveTeam => ({ source_id: tricode, canonical_id: null, tricode, identity_status: "verified", name: tricode, side, score: null });
  const teams = [team("DET", "away"), team("NYK", "home")];
  it("reads ESPN's spread as the home team's line", () => {
    // ESPN writes "NY -4.5"; the favourite comes from the sign and our own codes.
    expect(lineFavourite({ spread: -4.5 }, teams)).toEqual({ team: teams[1], points: 4.5 });
    expect(lineFavourite({ spread: 3 }, teams)).toEqual({ team: teams[0], points: 3 });
    expect(lineFavourite({ spread: 0 }, teams)).toBe("even");
    expect(lineFavourite({ spread: null }, teams)).toBeNull();
    expect(lineFavourite(null, teams)).toBeNull();
  });
});

it("records read with an en dash", () => {
  expect(formatRecord("2-3")).toBe("2–3");
  expect(formatRecord("10-0")).toBe("10–0");
  expect(formatRecord(null)).toBeNull();
  expect(formatRecord("2-3-1")).toBe("2-3-1");
});

describe("the card's sealed call (W4)", () => {
  const sealed = { status: "sealed" as const, model: "original" as const, home_win: 0.2875, favourite: "away" as const, probability: 0.7125, toss_up: false, captured_at: "2026-11-12T19:10:34+00:00", right: null };
  it("shows nothing before any real seal and says so when none was sealed", () => {
    expect(predictionCall({ status: "scheduled", prediction: null })).toBeNull();
    expect(predictionCall({ status: "scheduled", prediction: { status: "no_seal" } })?.kind).toBe("none");
  });
  it("names the favourite, a toss-up, the pregame call in play and the graded final", () => {
    expect(predictionCall({ status: "scheduled", prediction: sealed })).toMatchObject({ kind: "favours", side: "away", percent: 71 });
    expect(predictionCall({ status: "scheduled", prediction: { ...sealed, toss_up: true } })?.kind).toBe("toss_up");
    expect(predictionCall({ status: "in_progress", prediction: sealed })?.kind).toBe("pregame");
    expect(predictionCall({ status: "final", prediction: { ...sealed, right: false } })).toMatchObject({ kind: "called", right: false });
  });
  it("names the model only in the title", () => {
    expect(predictionCall({ status: "scheduled", prediction: sealed })?.title).toMatch(/^CourtLens' own read \(Original model\): the sealed tip-off probability, sealed 2:10 PM EST/);
  });
  it("carries the call with the betting line beside it, only when the seal had a line", () => {
    expect(predictionCall({ status: "scheduled", prediction: sealed })?.withLine).toBeUndefined();
    expect(predictionCall({ status: "scheduled", prediction: { ...sealed, market_informed_home_win: null } })?.withLine).toBeUndefined();
    expect(predictionCall({ status: "scheduled", prediction: { ...sealed, market_informed_home_win: 0.158 } })).toMatchObject({ side: "away", percent: 71, withLine: { side: "away", percent: 84 } });
    expect(predictionCall({ status: "final", prediction: { ...sealed, market_informed_home_win: 0.56 } })?.withLine).toEqual({ side: "home", percent: 56 });
  });
});
