import { describe, expect, it } from "vitest";
import { withDirection } from "./direction";

describe("withDirection", () => {
  it("adds Lower is better as its own sentence", () => {
    expect(withDirection("Points allowed per 100 defensive possessions", true)).toBe("Points allowed per 100 defensive possessions. Lower is better.");
    expect(withDirection("Turnovers per 75 possessions.", true)).toBe("Turnovers per 75 possessions. Lower is better.");
    expect(withDirection("Opponent free throw rate;", true)).toBe("Opponent free throw rate. Lower is better.");
  });

  it("leaves text alone when higher is better or it already says so", () => {
    expect(withDirection("Points scored per 100 possessions", false)).toBe("Points scored per 100 possessions");
    expect(withDirection("Fast-break points allowed, lower is better (per 100)", true)).toBe("Fast-break points allowed, lower is better (per 100)");
  });
});
