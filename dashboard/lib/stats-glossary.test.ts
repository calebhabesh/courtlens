import { describe, expect, it } from "vitest";
import { glossaryDefinition, glossaryEntries, glossaryName, glossaryPlain, glossaryShortName, metricHints } from "./stats-glossary";
import type { MetricDefinition } from "./types";

const metric = (key: string, short_name = key.toUpperCase(), display_name = short_name, formula = key): MetricDefinition => ({
  key, version: "v3", display_name, short_name, category: "efficiency", unit: "x", formula, denominator: null,
  phase_scope: [], default_sort_direction: "desc", limitations: []
});

describe("stats glossary copy", () => {
  it("describes every catalog family instead of repeating the metric name", () => {
    for (const key of ["pts_per_game", "reb_total_per_game", "ast_per_36", "rapm_3y", "dbpr", "onoff_net_rating", "team_tov_pct", "impact_rts"]) {
      const text = glossaryPlain(metric(key));
      expect(text, key).not.toBe(key.toUpperCase());
      expect(text.length, key).toBeGreaterThan(20);
    }
    expect(glossaryPlain(metric("ast_per_game"))).toBe("Passes that directly lead to a made basket by a teammate, averaged per game.");
  });

  it("shows readable short forms, never backend field names", () => {
    expect(glossaryShortName(metric("pts_per_game", "PPG"))).toBe("PPG");
    expect(glossaryShortName(metric("team_possessions_estimated", "POSS_EST"))).toBe("POSS");
  });

  it("collapses catalog aliases with the same meaning", () => {
    const entries = glossaryEntries([metric("reb", "REB", "Total Rebounds", "sum(r)"), metric("reb_total", "REB", "Total Rebounds", "sum(r)")]);
    expect(entries).toHaveLength(1);
  });
});

describe("glossary structure: abbreviation, full name, definition", () => {
  it("spells abbreviations out as full names", () => {
    expect(glossaryName(metric("impact_three_point_rate", "3PR", "3PR"))).toBe("Three-Point Attempt Rate");
    expect(glossaryName(metric("bpr_2y", "2Y BPR", "2Y BPR"))).toBe("Box Prior RAPM (2 seasons)");
    expect(glossaryName(metric("on_net_rating", "Net on", "Net on"))).toBe("Net Rating On Court");
  });
  it("never opens a definition by restating its name", () => {
    for (const [key, name] of [["ctov_pct", "Creation-Adjusted Turnover Percentage"], ["on_ball_pct", "On-Ball Percentage"],
      ["pts_created", "Points Created"], ["offensive_load", "Offensive Load"], ["impact_rts", "rTS"], ["bpr", "1Y BPR"], ["o_ts", "oTS"]]) {
      const entry = metric(key, name, name);
      const plain = glossaryPlain(entry).toLowerCase();
      expect(plain.startsWith(glossaryName(entry).toLowerCase())).toBe(false);
      expect(plain.startsWith(name.toLowerCase())).toBe(false);
    }
  });
});

describe("glossary generated from the catalog (R11)", () => {
  it("describes a metric without written copy from its catalog fields, never its name alone", () => {
    const bpm = { ...metric("bbref_bpm", "BPM", "Box Plus/Minus", "Basketball-Reference BPM 2.0"), unit: "points per 100 possessions", good_direction: "high" } as MetricDefinition;
    expect(glossaryPlain(bpm)).toBe("Basketball-Reference BPM 2.0, in points per 100 possessions. Higher is better.");
  });
});

describe("lower-is-better direction", () => {
  it("ends a low-direction definition with Lower is better, once", () => {
    const tov = { ...metric("tov", "TOV", "Turnovers"), good_direction: "low" } as MetricDefinition;
    expect(glossaryDefinition(tov)).toBe("Possessions lost to the opponent through a steal, violation, offensive foul or ball out of bounds. Lower is better.");
    expect(metricHints([tov]).tov.description).toBe(glossaryDefinition(tov));
    expect(glossaryEntries([tov])[0].plain).toBe(glossaryDefinition(tov));
    // Catalog-generated copy already says it.
    const allowed = { ...metric("opp_pts", "OPP", "Opponent points", "Opponent points per 100"), unit: "points", good_direction: "low" } as MetricDefinition;
    expect(glossaryDefinition(allowed)).toBe("Opponent points per 100, in points. Lower is better.");
  });

  it("leaves high and undeclared directions alone", () => {
    expect(glossaryDefinition({ ...metric("pts"), good_direction: "high" } as MetricDefinition)).toBe(glossaryPlain(metric("pts")));
    expect(glossaryDefinition(metric("pts"))).toBe(glossaryPlain(metric("pts")));
  });
});
