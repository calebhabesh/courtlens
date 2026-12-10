"use client";

import { IntentLink } from "@/components/intent-link";
import { Suspense, type CSSProperties } from "react";
import { awayFirst, easternToday, formatRecord, gameStatus, lineFavourite, liveRead, nearestGameDate, predictionCall, seasonOf, sourceErrorText, teamCode, teamFullName, validSlate, type LiveGame, type LiveSlateData, type LiveTeam } from "@/lib/live";
import { formatDate } from "@/lib/format-date";
import { band, metric, signed, type HeadToHead, type TrialRead, type WinProbabilityPage, type WorkedExample } from "@/lib/win-probability";
import { CourtLensSays } from "./brand";
import { Skeleton } from "./ui/skeleton";
import { SkelLines, SkelText } from "./ui/content-skeletons";
import { DateStrip } from "./live-board";
import { teamColors } from "./live-game";
import { logoTeam } from "./live-panel";
import { TeamLogo } from "./team-logo";
import { VenueTag } from "./venue-tag";
import { Icon, type IconName } from "./ui/icon";
import { PredictionBody } from "./live-prediction";
import { ResearchSection } from "./research/research-page";
import { useFeed, useUrlState } from "./stats-feed-ui";
import { GatedNote } from "./ui/gated-note";
import { ButtonSummary } from "./ui/kit";
import { CalibrationChart } from "./win-probability-research";
import { ModelFlow, type FlowOption } from "./win-probability-flow";
import { gameHref } from "@/lib/entity-links";

/**
 * W5: the v4 sections above the evidence. Every number is served: the head-to-head summary the
 * nightly job writes, its calibration, the worked example the rule picked and the do-no-harm check.
 * Before the first scored game, and in the offseason, each section says what it is waiting for.
 * Round 3 (2026-11-12): full team names, the favourite's side shaded in its colour, the model as a
 * flow diagram, and the long notes behind disclosures.
 */

const vars = (values: Record<`--${string}`, string>) => values as CSSProperties;
const whole = (n: number) => n.toLocaleString("en-US");
const pct = (right: number, games: number) => games ? `${Math.round((right / games) * 100)}%` : "—";
const RESULT_WORDS: Record<string, string> = { better: "better", worse: "worse", inconclusive: "no clear difference" };

function Toggle({ label, id, children }: { label: string; id?: string; children: React.ReactNode }) {
  return <details className="wp-toggle" id={id}>
    <ButtonSummary size="sm" variant="ghost" iconAfter="chevron-down">{label}</ButtonSummary>
    <div className="wp-toggle-body">{children}</div>
  </details>;
}

// ---- 2. The prediction board: a date strip and one card per game, the call first --------------------------------------

/** `unread`: ESPN has not answered for this date, with why (a read with no games is not "no games"). */
type Board = { day: string; games: LiveGame[]; calendar: string[]; today: boolean; fallback: boolean; unread?: string };

async function loadBoard(wanted: string | null, signal: AbortSignal): Promise<Board> {
  const today = easternToday();
  const day = wanted ?? today;
  const first = await liveRead<LiveSlateData>(`?slate_date=${day}`, signal);
  const calendar = first.data?.calendar ?? [];
  const games = first.data?.games ?? [];
  if (!first.data) return { day, games, calendar, today: day === today, fallback: false, unread: first.error ? `${sourceErrorText(first.error)}.` : "ESPN has not been read for this date yet." };
  if (games.length || wanted) return { day, games, calendar, today: day === today, fallback: false };
  // No games today: the latest earlier slate, so its calls and results show.
  const earlier = nearestGameDate(calendar.filter(d => d < today), today);
  if (!earlier) return { day, games: [], calendar, today: true, fallback: false };
  const read = await liveRead<LiveSlateData>(`?slate_date=${earlier}`, signal);
  return { day: earlier, games: read.data?.games ?? [], calendar, today: false, fallback: true };
}

function TeamSide({ team, season, game, favoured }: { team: LiveTeam; season: string; game: LiveGame; favoured: boolean }) {
  const played = game.status === "in_progress" || game.status === "final";
  return <span className="wpc-team" data-side={team.side} data-favoured={favoured || undefined} data-lost={(game.status === "final" && team.winner === false) || undefined}>
    <TeamLogo team={logoTeam(team)} season={season} size={52} />
    <span className="wpc-team-text">
      <VenueTag side={team.side} />
      <strong className="wpc-name" data-code={teamCode(team)}>{teamFullName(team, season)}</strong>
      {played ? <span className="wpc-sub"><strong className="wpc-score">{team.score ?? "—"}</strong></span> : formatRecord(team.record) && <span className="wpc-sub">{formatRecord(team.record)}</span>}
    </span>
  </span>;
}

export function PredictionCard({ game }: { game: LiveGame }) {
  const [away, home] = awayFirst(game.teams);
  const season = seasonOf(game.slate_date);
  const p = game.prediction;
  const sealed = p?.status === "sealed" && p.home_win != null ? p.home_win : null;
  const call = predictionCall(game);
  const fav = sealed == null ? null : sealed >= 0.5 ? home : away;
  const line = game.status === "scheduled" ? lineFavourite(game.odds, game.teams) : null;
  const href = gameHref({ espnId: game.source_id, date: game.slate_date }, { tab: "pregame", params: { from: "win-probability" } })!;
  const outs = game.status === "scheduled" ? [away, home].filter(t => t.out) : [];
  const withLine = call?.withLine ? { team: call.withLine.side === "home" ? home : away, percent: call.withLine.percent } : null;
  return <IntentLink className="wpc" href={href} data-status={game.status} data-game={game.source_id} data-home-win={sealed ?? undefined} data-favoured={fav?.side}
    aria-label={`${away.name} at ${home.name}, ${gameStatus(game)}${fav && sealed != null ? `. CourtLens: ${teamCode(fav)} ${Math.round(Math.max(sealed, 1 - sealed) * 100)}% to win` : ""}. Open the game and why.`}
    style={teamColors(game.teams, season)}>
    <span className="wpc-head">
      <span className="wpc-status">{game.status === "in_progress" && <span className="live-dot" aria-hidden="true" />}{gameStatus(game)}</span>
      <span className="wpc-why">Why{fav ? ` ${teamCode(fav)}` : ""}<Icon name="right" size={14} /></span>
    </span>
    <span className="wpc-teams">
      <TeamSide team={away} season={season} game={game} favoured={fav === away} />
      {sealed != null ? <span className="wpc-pcts" aria-hidden="true">
        <span data-favoured={fav === away || undefined}>{Math.round((1 - sealed) * 100)}%</span>
        <span data-favoured={fav === home || undefined}>{Math.round(sealed * 100)}%</span>
      </span> : <span className="wpc-pcts wpc-none" aria-hidden="true">—</span>}
      <TeamSide team={home} season={season} game={game} favoured={fav === home} />
    </span>
    {sealed != null && <span className="wpc-bar" aria-hidden="true" style={vars({ "--wpc-away": `${(1 - sealed) * 100}%` })}><span data-side="away" /><span data-side="home" /></span>}
    <span className="wpc-foot">
      {call && call.kind !== "none" && fav ? <span className="wpc-call" data-call={call.kind} data-right={call.right == null ? undefined : String(call.right)} title={call.title}>
        <span className="wpc-call-lead">{call.kind === "favours" ? <><CourtLensSays size={11} /> favors</> : { toss_up: "Toss-up, leaning", pregame: "Pregame call:", called: "Called" }[call.kind]}</span>
        <span className="wpc-pick"><TeamLogo team={logoTeam(fav)} season={season} size={18} /><strong>{teamFullName(fav, season)}</strong></span>
        {call.kind === "called" && call.right != null && <span className="wpc-mark"><Icon name={call.right ? "check" : "close"} size={14} /><span>{call.right ? "RIGHT" : "WRONG"}</span></span>}
      </span> : <span className="wpc-call" data-call="none">{p ? "No prediction was sealed for this game" : "Before CourtLens sealed predictions"}</span>}
      {(withLine || line || outs.length > 0) && <span className="wpc-chips">
        {withLine && <span className="wpc-with-line" data-field="with-line" title="The same seal with the betting line: the Market-informed model, on trial beside CourtLens' own read"><span>With the line:</span> <TeamLogo team={logoTeam(withLine.team)} season={season} size={16} /><span>{teamCode(withLine.team)} {withLine.percent}%</span></span>}
        {line && <span className="wpc-line" title={`The betting line (${game.odds?.provider ?? "sportsbook"})`}><span>Line:{line === "even" ? " even" : ""}</span>{line !== "even" && <> <TeamLogo team={logoTeam(line.team)} season={season} size={16} /><span>{teamCode(line.team)} by {line.points}</span></>}</span>}
        {outs.length > 0 && <span className="wpc-out" title="Players ESPN lists as Out">{outs.map(t => <span key={t.side} className="wpc-out-team"><TeamLogo team={logoTeam(t)} season={season} size={16} /><span>{t.out} out</span></span>)}</span>}
      </span>}
    </span>
  </IntentLink>;
}

function Board({ board, loading, error, day }: { board: Board | null; loading: boolean; error: string | undefined; day: string | null }) {
  const href = (d: string) => `/research/win-probability?day=${d}`;
  const label = !board ? "Tonight's games" : board.today ? "Tonight's games" : formatDate(board.day);
  return <ResearchSection id="slate" icon="activity" title={label} aside={<IntentLink href={board ? `/live/${board.day}` : "/live"} className="wp-link">Open on Live</IntentLink>}>
    {board && <DateStrip slate={board.day} calendar={board.calendar} href={href} />}
    {loading && !board ? <p className="wp-note" role="status">Loading the games…</p>
      : error ? <GatedNote tone="warning">The games are unavailable right now.</GatedNote>
      : board?.unread ? <GatedNote why={board.unread}>ESPN hasn&apos;t answered for this date yet.</GatedNote>
      : board && board.games.length ? <>
        <ol className="wpc-grid" aria-label="Predictions" aria-busy={loading || undefined}>{board.games.map(game => <li key={game.source_id}><PredictionCard game={game} /></li>)}</ol>
        <p className="wp-note wpc-caption" data-field="slate-day" data-day={board.day}>{board.fallback ? `No games today. The latest slate, ${formatDate(board.day)}. ` : ""}{board.today || board.fallback ? "Sealed before tip-off; the chance does not move during the game. Open a game for the live chart and the why." : "Each call as sealed before tip-off, and whether it was right."}</p>
      </> : <p className="wp-lead" data-field="slate-empty">{day ? "No games on this day." : "No games are scheduled. The first slate of the next season appears here with CourtLens' call for each game."}</p>}
  </ResearchSection>;
}

// ---- 3. Track record ------------------------------------------------------------------------------------------------------

function RecordTile({ name, sub, icon, right, games, tone }: { name: string; sub: string; icon: IconName; right: number | null; games: number; tone: "serving" | "plain" }) {
  const share = right != null && games ? right / games : null;
  return <div className="wp-tile" data-tone={tone}>
    <dt><span className="wp-tile-icon"><Icon name={icon} size={16} /></span><span>{name}<small>{sub}</small></span></dt>
    <dd>{right != null && games ? `${whole(right)} of ${whole(games)}` : "—"}<span className="wp-tile-pct">{share != null ? pct(right!, games) : "graded when each game ends"}</span></dd>
    <span className="wp-tile-meter" aria-hidden="true" style={vars({ "--wp-share": `${(share ?? 0) * 100}%` })} />
  </div>;
}

export function TrackRecord({ data }: { data: WinProbabilityPage }) {
  const h = data.head_to_head;
  const cal = data.head_to_head_calibration;
  const rec = h?.record_of_calls;
  const graded = !!rec && rec.games > 0;
  const tossUps = rec ? rec.toss_ups_by_model?.original ?? rec.toss_ups : 0;
  return <ResearchSection id="track-record" icon="target" title="Track Record">
    {graded ? <p className="wp-lead" data-field="record" data-games={rec.games} data-market={rec.market_informed} data-original={rec.original}>
      On {whole(rec.games)} {rec.games === 1 ? "game" : "games"} since the Market-informed model&apos;s freeze, CourtLens&apos; own read picked the winner {whole(rec.original)} times ({pct(rec.original, rec.games)}).
    </p> : <p className="wp-lead" data-field="record-empty">No game graded yet. Each game is graded within 30 minutes of its final buzzer.</p>}
    <dl className="wp-tiles" data-field="record-table">
      <RecordTile name="CourtLens' Own Read" sub="Original model, leads" icon="chart" right={graded ? rec.original : null} games={rec?.games ?? 0} tone="serving" />
      <RecordTile name="With the Betting Line" sub="Market-informed, on trial" icon="scale" right={graded ? rec.market_informed : null} games={rec?.games ?? 0} tone="plain" />
      <RecordTile name="The Betting Line" sub="its favourite" icon="trend" right={graded && rec.line.games ? rec.line.right : null} games={rec?.line.games ?? 0} tone="plain" />
    </dl>
    {graded && <p className="wp-note">An even call counts half.{tossUps ? ` ${whole(tossUps)} ${tossUps === 1 ? "game was a toss-up" : "games were toss-ups"} (45% to 55%).` : ""}</p>}
    {cal && <>
      <CalibrationChart label="Calibration on the graded games" series={[{ name: "Own read (Original)", key: "courtlens", curve: cal.original.curve }, { name: "With the betting line", key: "baseline", curve: cal.market_informed.curve }]} />
      <p className="wp-note" data-field="calibration">When CourtLens says 70%, that team should win about 7 times in 10. Calibration error {metric(cal.original.calibration_error, 3)} (own read) and {metric(cal.market_informed.calibration_error, 3)} (with the betting line), {whole(cal.games)} games.</p>
    </>}
  </ResearchSection>;
}

// ---- 4. How the model works --------------------------------------------------------------------------------------------

function exampleGame(example: WorkedExample): LiveGame | null {
  const { game, why } = example;
  if (!game || !why) return null;
  const team = (side: "home" | "away"): LiveTeam => ({
    source_id: side === "home" ? why.home : why.away, canonical_id: null, tricode: side === "home" ? game.home : game.away, identity_status: "mapped",
    name: side === "home" ? game.home : game.away, side, score: side === "home" ? game.home_score : game.away_score,
  });
  return { source_id: game.game_id, canonical_id: null, identity_status: "mapped", slate_date: game.date, event_time: why.tip_off, status: "final", period: null, clock: null, teams: [team("away"), team("home")] };
}

export function HowItWorks({ data, games }: { data: WinProbabilityPage; games: LiveGame[] }) {
  const w = data.head_to_head?.model.w;
  const example = data.worked_example;
  const game = example ? exampleGame(example) : null;
  const options: FlowOption[] = games.filter(g => g.prediction?.status === "sealed").map(g => ({ game: g }));
  if (game && example?.why) options.push({ game, why: example.why, example: true });
  return <ResearchSection id="how" icon="layers" title="How the model works">
    <p className="wp-lead" data-field="weight" data-w={w}>Four pregame inputs add up to CourtLens&apos; own read, and an in-game engine turns that margin into a win chance, play by play. That is the number CourtLens leads with. A second model, on trial, {w != null && w >= 0.995 ? "swaps the own read for the betting line (the fit gave the line a weight of 100%)" : `moves the own read toward the betting line by a fitted weight${w != null ? ` of ${Math.round(w * 100)}%` : ""}`}; its number is shown beside as &ldquo;with the line&rdquo;.</p>
    <ModelFlow options={options} data={data} />
    {example?.why && game ? <Toggle label="The worked example, in full">
      <p className="wp-note" data-field="example-rule">Chosen by rule: {example.rule.replace(/^./, c => c.toLowerCase())}</p>
      <div className="wp-example" data-field="example" data-game={game.source_id}>
        <PredictionBody why={example.why} game={game} />
        <IntentLink className="wp-link" href={gameHref({ espnId: game.source_id, date: game.slate_date }, { tab: "pregame" })!} prefetch={false}>Open this game on Live</IntentLink>
      </div>
    </Toggle> : <p className="wp-note" data-field="example-empty">Worked example: {example?.rule.replace(/^The first/, "the first").replace(/\.$/, "") ?? "the first graded game that meets the rule"}. None yet.</p>}
  </ResearchSection>;
}

// ---- 5. The trial -------------------------------------------------------------------------------------------------------------

function ReadRows({ read }: { read: TrialRead }) {
  return <dl className="wp-record" data-field="trial-read" data-games={read.games}>
    <div data-field="v1" data-value={read.v1.mean} data-low={read.v1.low} data-high={read.v1.high}><dt>V1, pregame margin (squared error, points²)</dt><dd>{signed(read.v1.mean, 2)} <span className="wp-name-sub">{band(read.v1, 2)} · {RESULT_WORDS[read.v1.result] ?? read.v1.result}</span></dd></div>
    <div data-field="v2" data-value={read.v2.mean} data-low={read.v2.low} data-high={read.v2.high}><dt>V2, whole game (log loss)</dt><dd>{signed(read.v2.mean)} <span className="wp-name-sub">{band(read.v2)} · {RESULT_WORDS[read.v2.result] ?? read.v2.result}</span></dd></div>
  </dl>;
}

export function Trial({ data }: { data: WinProbabilityPage }) {
  const h: HeadToHead | null | undefined = data.head_to_head;
  const verdict = h?.reads.find(r => r.kind === "verdict");
  const final = h?.reads.find(r => r.kind === "final");
  const notes = data.protocol_notes ?? [];
  return <ResearchSection id="trial" icon="scale" title="The trial: Original against Market-informed">
    <p className="wp-lead">Does the betting line make CourtLens better? Both models are graded on the same games.</p>
    {h ? <>
      <div className="wp-progress" data-field="trial-progress" data-games={h.games} data-at={h.verdict_at_games} style={vars({ "--wp-share": `${Math.min(1, h.games / h.verdict_at_games) * 100}%`, "--wp-from": `${(h.report_from_games / h.verdict_at_games) * 100}%` })}>
        <span className="wp-progress-label"><strong>{whole(h.games)}</strong> of {whole(h.verdict_at_games)} games</span>
        <span className="wp-progress-track" aria-hidden="true"><span /></span>
        <meter className="sr-only" min={0} max={h.verdict_at_games} value={Math.min(h.games, h.verdict_at_games)} aria-label="Games toward the verdict" />
        <span className="wp-progress-marks" aria-hidden="true"><span>0</span><span className="wp-progress-from">{whole(h.report_from_games)}: running numbers</span><span>verdict at {whole(h.verdict_at_games)}</span></span>
      </div>
      {verdict ? <><p className="wp-lead" data-field="verdict">The verdict, read at {whole(verdict.games)} games on {formatDate(verdict.read_at.slice(0, 10))}:</p><ReadRows read={verdict} /></>
        : <p className="wp-lead" data-field="too-early"><strong>Too early to call.</strong> The verdict is read once, at {whole(h.verdict_at_games)} games.{h.current ? " The running numbers below can change." : ` Running numbers appear from game ${whole(h.report_from_games)}.`}</p>}
      {!verdict && h.current && <ReadRows read={h.current} />}
      {final && <><p className="wp-note">The season&apos;s final read, {formatDate(final.read_at.slice(0, 10))}:</p><ReadRows read={final} /></>}
    </> : <GatedNote>The trial starts with the first graded game.</GatedNote>}
    <div className="wp-toggles">
      <Toggle label="How the trial works" id="trial-how">
        <p className="wp-note">The Market-informed model uses the betting line, which was expected to improve its pregame number. The trial asks whether it also beats the Original over whole games, on games neither model had seen. V1 compares pregame margin errors, V2 whole-game log loss; above zero, the Market-informed model did better.</p>
        {h && <p className="wp-note" data-field="serving" data-model={h.serving_model.model} data-registered={h.serving_model.registered_rule?.model}>{h.serving_model.model === "market_informed"
          ? `Live uses the Market-informed model: ${h.serving_model.reason}. If a read finds it worse, Live returns to the Original.`
          : h.serving_model.registered_rule
            ? `Live leads with CourtLens' own read (the Original model) and shows the Market-informed model's number beside it, by the owner's decision${h.serving_model.since ? ` of ${formatDate(h.serving_model.since)}` : ""}. The registered rule would show the ${h.serving_model.registered_rule.model === "market_informed" ? "Market-informed model" : "Original"}: ${h.serving_model.registered_rule.reason}. The trial is unaffected: both models are graded from the same seals. See the protocol notes.`
            : `Live uses the Original: ${h.serving_model.reason}.`}</p>}
      </Toggle>
      {notes.length > 0 && <Toggle label={`Protocol notes (${notes.length})`} id="protocol-notes">
        <ul className="wp-findings" data-field="protocol-notes">{notes.map(n => <li key={`${n.date}-${n.kind}`}><strong>{formatDate(n.date)}.</strong> {n.note}</li>)}</ul>
      </Toggle>}
    </div>
  </ResearchSection>;
}

// ---- The sections, sharing one read of the slate -------------------------------------------------------------------------

function V4Inner({ data }: { data: WinProbabilityPage }) {
  const { get } = useUrlState();
  const wanted = get("day");
  const day = wanted && validSlate(wanted) ? wanted : null;
  const { data: fresh, stale, error, loading } = useFeed([day], signal => loadBoard(day, signal));
  const board = fresh ?? stale ?? null;
  return <>
    <Board board={board} loading={loading} error={error} day={day} />
    <TrackRecord data={data} />
    <HowItWorks data={data} games={board?.games ?? []} />
    <Trial data={data} />
  </>;
}

export function WinProbabilityV4({ data }: { data: WinProbabilityPage }) {
  return <Suspense fallback={null}><V4Inner data={data} /></Suspense>;
}

/** The page body's loading state: tonight's games (date strip and game cards), then the track record tiles. */
export function WinProbabilityV4Skeleton() {
  const heading = (width: number) => <div className="rs-section-head"><span className="rs-heading"><Skeleton width={20} height={20} /><SkelText size="2xl" width={width} /></span></div>;
  return <>
    <section className="rs-section ui-skel-section-first" aria-hidden="true">
      {heading(200)}
      <div className="live-strip"><ol className="live-strip-days">{Array.from({ length: 7 }, (_, index) => <li key={index}><Skeleton width={52} height={56} /></li>)}</ol></div>
      <ol className="wpc-grid">{Array.from({ length: 6 }, (_, index) => <li key={index}><div className="wpc">
        <span className="wpc-head"><SkelText size="xs" width={40} /><SkelText size="xs" width={32} /></span>
        <span className="wpc-teams">
          <span className="wpc-team"><Skeleton variant="circle" width={52} height={52} /><span className="wpc-team-text"><SkelText size="sm" width={110} /><SkelText size="lg" width={36} /></span></span>
          <span className="wpc-team" data-side="home"><span className="wpc-team-text"><SkelText size="sm" width={110} /><SkelText size="lg" width={36} /></span><Skeleton variant="circle" width={52} height={52} /></span>
        </span>
        <span className="wpc-foot"><SkelText size="xs" width={180} /></span>
      </div></li>)}</ol>
    </section>
    <section className="rs-section" aria-hidden="true">
      {heading(160)}
      <SkelLines lines={1} size="sm" className="ui-skel-measure" />
      <dl className="wp-tiles">{[0, 1, 2].map(index => <div key={index} className="wp-tile"><Skeleton width={32} height={32} /><SkelText size="xl" width={72} /><SkelText size="sm" width={172} /></div>)}</dl>
    </section>
  </>;
}
